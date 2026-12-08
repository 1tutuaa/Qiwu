"""导购窗口的会话目录。直接读取已有检查点，旧窗口无需重新发消息就能找回。"""
import json
from contextlib import aclosing
from datetime import datetime
from uuid import UUID

from langchain_core.messages import HumanMessage, messages_from_dict
from ..persistence.checkpoints import read_session_checkpoints
from ..persistence.evidence import ToolEvidence


def browser_session(identifier):
    # 商城窗口由浏览器生成 UUID；同一演示账号的命名联调线程不出现在个人窗口列表里。
    try:
        value = UUID(identifier)
        return value.version == 4 and str(value) == identifier
    except ValueError:
        return False


def session_title(messages):
    for message in messages:
        if (isinstance(message, HumanMessage) and not (message.id or "").startswith("action:")
                and isinstance(message.content, str) and message.content.strip()):
            return " ".join(message.content.split())[:60]
    return None


async def list_browser_sessions(store, owner):
    identifiers = [identifier for identifier in store.session_ids(owner) if browser_session(identifier)]
    rows = []
    evidence = None
    async with aclosing(read_session_checkpoints(store, owner, identifiers)) as checkpoints:
        async for checkpoint in checkpoints:
            messages = checkpoint.messages
            if checkpoint.history_archives:
                if evidence is None:
                    evidence = ToolEvidence(store)
                payload = evidence.payload(owner, checkpoint.session_id, checkpoint.history_archives[0])
                messages = messages_from_dict(json.loads(payload)["messages"])
            if title := session_title(messages):
                updated_at = int(datetime.fromisoformat(checkpoint.timestamp).timestamp() * 1000)
                rows.append({"id": checkpoint.session_id, "title": title, "updatedAt": updated_at})
    return sorted(rows, key=lambda row: (row["updatedAt"], row["id"]), reverse=True)
