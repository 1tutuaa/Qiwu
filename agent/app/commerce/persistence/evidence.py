"""复用 Globex 的完整证据与决策视图分离；证据查询始终按买家和会话隔离。"""
import hashlib
import json
from ..errors import BusinessError
from .history_lookup import excerpt, find_history_match, turn_text

class ToolEvidence:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tool_evidence(
                owner TEXT NOT NULL, session TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,session,id))""")

    def save(self, owner, session, value):
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True)
        identifier = hashlib.sha256(payload.encode()).hexdigest()
        with self.store.db() as db:
            db.execute("INSERT OR IGNORE INTO tool_evidence VALUES(?,?,?,?)", (owner, session, identifier, payload))
        return identifier

    def payload(self, owner, session, identifier):
        with self.store.db() as db:
            row = db.execute("SELECT payload FROM tool_evidence WHERE owner=? AND session=? AND id=?", (owner, session, identifier)).fetchone()
        if not row: raise BusinessError("EVIDENCE_NOT_FOUND", "本会话没有这条证据")
        return row[0]

    def search_history(self, owner, session, query):
        query = query.strip()
        if not 1 <= len(query) <= 120:
            raise ValueError("历史关键词需为 1 至 120 个字符")
        with self.store.db() as db:
            row = find_history_match(db, owner, session, query)
        if row is None:
            return {"matches": [], "historical": True}
        if row["tool_ref"]:
            ref = row["tool_ref"]
            text, anchor = self.payload(owner, session, ref), 0
        else:
            ref = f"{row['archive_id']}#{row['position']}"
            text, anchor = turn_text(self.payload(owner, session, row["archive_id"]), row["position"])
        match_at = text.index(query, anchor)
        hit = excerpt(text, match_at, ref)
        hit["source"] = "tool_result" if row["role"] == "tool" else "chat_archive"
        return {"matches": [hit], "historical": True}

    def read(self, owner, session, identifier, offset=0, limit=3000):
        if offset < 0 or not 1 <= limit <= 3000:
            raise ValueError("证据读取范围不合法")
        # 原证据引用读取完整 JSON；带 # 的引用读取命中的那一轮，不会翻到无关的帽子记录。
        ref, separator, index = identifier.partition("#")
        content = self.payload(owner, session, ref)
        if separator:
            if not index.isascii() or not index.isdecimal() or len(index) > 10:
                raise BusinessError("EVIDENCE_NOT_FOUND", "无效的历史消息引用")
            content, _ = turn_text(content, int(index))
        return {"evidence_ref": identifier, "content": content[offset:offset+limit],
                "next_offset": offset+limit if offset+limit < len(content) else None,
                "notice": "历史取证只供解释；价格、库存和订单状态仍需实时查询。"}


def project(value, identifier, limit=6000):
    """完整结果已落盘后才缩小输入；优先保留真实 SKU、金额和规则标识。"""
    encoded = json.dumps(value, ensure_ascii=False)
    if len(encoded) <= limit: return value
    view = {k:v for k,v in value.items() if k in {"error","message","nextCursor","policy_version","retrieval_mode","unanswerable"}}
    # 大购物袋的完整报价保存在业务表，历史只需保留卡 ID 即可恢复。
    if card := value.get("pending_action"):
        return {"pending_action": {key: card[key] for key in ("id", "kind", "status")},
                "executed": value.get("executed", False), "evidence_ref": identifier}
    if "products" in value:
        view["products"] = [{k:p.get(k) for k in ("skuId","productId","title","category","priceSource","priceCents","available","material","capacityMl","specification")} for p in value["products"][:8]]
    if "evidence" in value:
        view["evidence"] = [{**p, "content": str(p.get("content",""))[:500]} for p in value["evidence"][:4]]
    view.update({"evidence_ref":identifier,"notice":"结果过长已投影；缺失内容通过 read_tool_evidence 分页读取，不能猜测。"})
    if len(json.dumps(view,ensure_ascii=False)) > limit:
        view = {"evidence_ref":identifier,"notice":"结果过长，请 read_tool_evidence 分页读取。"}
    return view
