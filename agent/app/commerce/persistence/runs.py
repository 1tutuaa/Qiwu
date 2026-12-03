"""运行账本只记用量与结构化诊断，不记录提示词、工具参数、令牌或收货地址。"""
import json
import time
import uuid
from ..errors import BusinessError

class RunLedger:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_runs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, session TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS model_usage(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, charged INTEGER NOT NULL,
                    input_tokens INTEGER, output_tokens INTEGER, estimated INTEGER NOT NULL DEFAULT 1, elapsed_ms INTEGER);
                CREATE TABLE IF NOT EXISTS run_events(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    kind TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, details TEXT NOT NULL);
            """)

    def reserve(self, run, owner, session, tokens, limit, *, max_calls=None):
        call = uuid.uuid4().hex
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO agent_runs(id,owner,session,created) VALUES(?,?,?,?)", (run,owner,session,time.time()))
            row = db.execute("SELECT owner,session FROM agent_runs WHERE id=?", (run,)).fetchone()
            if row["owner"] != owner or row["session"] != session:
                raise BusinessError("FORBIDDEN", "运行记录不属于当前会话")
            # 主导购和两个专家共享一个 run_id；重启或再派发都不能重置已占用的调用次数。
            if max_calls is not None:
                calls = db.execute("SELECT COUNT(*) FROM model_usage WHERE run_id=?", (run,)).fetchone()[0]
                if calls >= max_calls:
                    raise BusinessError("TOKEN_BUDGET", "本轮导购和专家已达到调用上限，请根据现有结果继续。")
            count = db.execute("UPDATE agent_runs SET used=used+? WHERE id=? AND used+?<=?", (tokens,run,tokens,limit)).rowcount
            if count != 1: raise BusinessError("TOKEN_BUDGET", "本轮用量已达上限，请缩小问题后开启下一轮；已保存的确认卡仍有效")
            db.execute("INSERT INTO model_usage(id,run_id,charged) VALUES(?,?,?)", (call,run,tokens))
        return call

    def settle(self, call, usage, elapsed):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM model_usage WHERE id=?", (call,)).fetchone()
            if row is None or row["elapsed_ms"] is not None: return
            valid = usage and all(isinstance(usage.get(k),int) and usage[k]>=0 for k in ("input_tokens","output_tokens","total_tokens"))
            if valid:
                actual = max(usage["total_tokens"], usage["input_tokens"]+usage["output_tokens"])
                db.execute("UPDATE agent_runs SET used=used+? WHERE id=?", (actual-row["charged"],row["run_id"]))
                db.execute("UPDATE model_usage SET charged=?,input_tokens=?,output_tokens=?,estimated=0,elapsed_ms=? WHERE id=?",
                           (actual,usage["input_tokens"],usage["output_tokens"],elapsed,call))
            else: db.execute("UPDATE model_usage SET elapsed_ms=? WHERE id=?", (elapsed,call))

    def event(self, run, kind, name, status, elapsed, **details):
        safe = {k:v for k,v in details.items() if k in {"code","order_id","action_id","input_estimate","retryable","cached_input_tokens"}}
        with self.store.db() as db:
            db.execute("INSERT INTO run_events(run_id,kind,name,status,elapsed_ms,details) VALUES(?,?,?,?,?,?)",
                       (run,kind,name,status,elapsed,json.dumps(safe,ensure_ascii=False)))

    def prepared_actions(self, run, owner, session):
        with self.store.db() as db:
            rows = db.execute("""SELECT DISTINCT json_extract(e.details,'$.action_id') AS card
                FROM run_events e JOIN agent_runs r ON r.id=e.run_id
                WHERE r.id=? AND r.owner=? AND r.session=? AND e.kind='tool'
                  AND json_extract(e.details,'$.action_id') IS NOT NULL""", (run, owner, session))
            return [r[0] for r in rows]

    def summary(self, run, owner, session):
        with self.store.db() as db:
            row = db.execute("SELECT used FROM agent_runs WHERE id=? AND owner=? AND session=?", (run,owner,session)).fetchone()
            if row is None: return None
            counts = db.execute("SELECT COUNT(*) calls,COALESCE(SUM(estimated),0) estimated FROM model_usage WHERE run_id=?", (run,)).fetchone()
            return {"charged_tokens":row["used"],"model_calls":counts["calls"],"estimated_calls":counts["estimated"]}
