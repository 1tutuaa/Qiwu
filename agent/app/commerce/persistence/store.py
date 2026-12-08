"""SQLite 保存会话归属与不可变确认卡，图状态交给原生 checkpointer。

同一确认号同时充当 Java 下单幂等键。即使确认后断网/进程重启，恢复时也不会另建订单。
会话和卡片均绑定 Java 验证后的用户身份，不接受浏览器提供的 userId。
"""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from ..errors import BusinessError


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, owner TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, session TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, result TEXT);
                CREATE TABLE IF NOT EXISTS prepare_calls(call_key TEXT PRIMARY KEY, action_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS shopping_preferences(
                    owner TEXT NOT NULL, scope TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL,
                    source_session TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(owner, scope, attribute));
                CREATE TABLE IF NOT EXISTS preference_calls(
                    owner TEXT NOT NULL, session TEXT NOT NULL, call_id TEXT NOT NULL,
                    PRIMARY KEY(owner, session, call_id));
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def session(self, identifier, owner):
        """登记并核验会话归属，聊天消息由 checkpointer 管理。"""
        with self.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO sessions(id,owner) VALUES(?,?)",
                (identifier, owner),
            )
            row = db.execute(
                "SELECT * FROM sessions WHERE id=?", (identifier,)
            ).fetchone()
            if row["owner"] != owner:
                raise BusinessError("FORBIDDEN", "会话不属于当前用户")

    def session_ids(self, owner):
        with self.db() as db:
            return [row["id"] for row in db.execute("SELECT id FROM sessions WHERE owner=?", (owner,))]

    def completed(self, session, owner):
        """业务回执是独立事实：即使图写入失败，也能在下次读取时补齐。"""
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM actions WHERE session=? AND owner=? AND status='DONE' ORDER BY created,id",
                (session, owner),
            ).fetchall()
        return [self.card(row) for row in rows]

    def prepared(self, owner, session, kind, call_id):
        if not call_id:
            return None
        key = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([owner, session, kind, call_id])).hex
        with self.db() as db:
            row = db.execute("SELECT a.* FROM prepare_calls p JOIN actions a ON a.id=p.action_id WHERE p.call_key=? AND a.owner=?", (key, owner)).fetchone()
        return self.card(row) if row else None

    def prepare(self, owner, session, kind, payload, call_id=None):
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        # 图在 tools 节点中途失败时会重跑该节点。固定调用 ID 必须复用原卡，
        # 包括已完成、已拒绝和已过期的卡；不能在恢复时生成一个新的业务动作。
        identifier = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([owner, session, kind, call_id])).hex if call_id else uuid.uuid4().hex
        with self.db() as db:
            existing = db.execute("SELECT a.* FROM prepare_calls p JOIN actions a ON a.id=p.action_id WHERE p.call_key=? AND a.owner=?", (identifier, owner)).fetchone() if call_id else None
            if existing:
                return self.card(existing)
            # 模型在同一会话重复准备相同内容时，复用未处理卡片。
            row = db.execute(
                "SELECT * FROM actions WHERE owner=? AND session=? AND kind=? AND payload=? AND status='PENDING' AND created>?",
                (owner, session, kind, serialized, time.time() - 1800),
            ).fetchone()
            if row:
                if call_id:
                    db.execute("INSERT INTO prepare_calls VALUES(?,?)", (identifier, row["id"]))
                return self.card(row)
            db.execute(
                "INSERT INTO actions VALUES(?,?,?,?,?,'PENDING',?,NULL)",
                (identifier, owner, session, kind, serialized, time.time()),
            )
            if call_id:
                db.execute("INSERT INTO prepare_calls VALUES(?,?)", (identifier, identifier))
        return self.get(identifier, owner)

    def prepare_cart_card(self, identifier, owner, session, payload):
        # 两个入口同时报价时只发布先落库的卡，双方随后确认同一个 quoteId。
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO actions VALUES(?,?,?,'order',?,'PENDING',?,NULL)",
                       (identifier, owner, session, json.dumps(payload, ensure_ascii=False), time.time()))
        return self.get(identifier, owner)

    def find(self, identifier, owner):
        with self.db() as db:
            row = db.execute("SELECT * FROM actions WHERE id=? AND owner=?", (identifier, owner)).fetchone()
        return self.card(row) if row else None

    def get(self, identifier, owner):
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM actions WHERE id=? AND owner=?", (identifier, owner)
            ).fetchone()
        if not row:
            raise BusinessError("NOT_FOUND", "确认卡不存在或不属于当前用户")
        return self.card(row)

    def session_cards(self, session, owner):
        with self.db() as db:
            rows = db.execute("SELECT * FROM actions WHERE session=? AND owner=?", (session, owner))
            return {r["id"]: self.card(r) for r in rows}

    def pending(self, session, owner):
        now = time.time()
        with self.db() as db:
            rows = db.execute(
                """SELECT * FROM actions WHERE session=? AND owner=? AND
                   (status='RETRY' OR (status='PENDING' AND created>? AND
                    (kind!='order' OR json_extract(payload,'$.expiresAt') IS NULL OR
                     CAST(json_extract(payload,'$.expiresAt') AS INTEGER)>?)))
                   ORDER BY created DESC LIMIT 5""",
                (session, owner, now - 1800, int(now * 1000)),
            ).fetchall()
        return [self.card(row) for row in rows]

    def status(self, identifier, owner, status, result=None):
        with self.db() as db:
            db.execute(
                "UPDATE actions SET status=?,result=? WHERE id=? AND owner=?",
                (
                    status,
                    json.dumps(result, ensure_ascii=False)
                    if result is not None
                    else None,
                    identifier,
                    owner,
                ),
            )

    @staticmethod
    def card(row):
        payload = json.loads(row["payload"])
        deadline = int((row["created"] + 1800) * 1000)
        if row["kind"] == "order" and payload.get("expiresAt") is not None:
            deadline = min(deadline, int(payload["expiresAt"]))
        return {
            "id": row["id"],
            "session_id": row["session"],
            "kind": row["kind"],
            "payload": payload,
            "expiresAt": deadline,
            "status": row["status"],
            "created": row["created"],
            "result": json.loads(row["result"]) if row["result"] else None,
        }
