"""导购窗口的会话目录。直接读取已有检查点，旧窗口无需重新发消息就能找回。"""
import json
from datetime import datetime
from uuid import UUID

from langchain_core.messages import HumanMessage, messages_from_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from ..persistence.evidence import ToolEvidence


def browser_session(identifier):
    # 商城窗口由浏览器生成 UUID；同一演示账号的命名联调线程不出现在个人窗口列表里。
    try:
        value = UUID(identifier)
        return value.version == 4 and str(value) == identifier
    except ValueError:
        return False


async def list_browser_sessions(store, owner):
    with store.db() as db:
        identifiers = [r[0] for r in db.execute("SELECT id FROM sessions WHERE owner=?", (owner,))
                       if browser_session(r[0])]
    path = store.path.parent / "checkpoints.sqlite3"
    if not identifiers or not path.is_file():
        return []
    rows = []
    evidence = ToolEvidence(store)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        for identifier in identifiers:
            checkpoint = await saver.aget({"configurable": {"thread_id": f"shop:{owner}:{identifier}", "checkpoint_ns": ""}})
            if not checkpoint:
                continue
            state = checkpoint["channel_values"]
            messages = state.get("messages", [])
            if refs := state.get("history_archives"):
                first = json.loads(evidence.payload(owner, identifier, refs[0]))
                messages = messages_from_dict(first["messages"])
            title = next((m.content for m in messages if isinstance(m, HumanMessage)
                          and not (m.id or "").startswith("action:") and isinstance(m.content, str) and m.content.strip()), None)
            if title:
                rows.append({"id": identifier, "title": " ".join(title.split())[:60],
                             "updatedAt": int(datetime.fromisoformat(checkpoint["ts"]).timestamp() * 1000)})
    return sorted(rows, key=lambda row: (row["updatedAt"], row["id"]), reverse=True)
