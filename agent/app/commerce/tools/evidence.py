import asyncio
from typing import Annotated
from langchain_core.tools import tool
from pydantic import Field
from ..persistence.evidence import ToolEvidence

def build_evidence_tools(store, owner, session):
    evidence = ToolEvidence(store)
    @tool
    async def read_tool_evidence(
        evidence_ref: Annotated[str, Field(description="工具结果或历史命中片段的证据引用，按返回原值传入。")],
        offset: Annotated[int, Field(ge=0, description="起始字符位置。首次从 0 开始，续读时传上次返回的 next_offset。")] = 0,
    ) -> dict:
        """凭引用展开本会话的证据，每页最多 3000 个字符。"""
        return evidence.read(owner, session, evidence_ref, offset)

    @tool
    async def search_history(
        query: Annotated[str, Field(min_length=1, max_length=120, description="过去原话中可能连续出现的关键词，如商品名、独特描述或 SKU。")],
    ) -> dict:
        """用关键词回查本会话历史。优先查已归档对话，再查原始工具证据；最多返回一条字面匹配的摘录和引用。"""
        # SQLite 按会话扫描归档时，不占住其他买家的 SSE 事件循环；连接在线程内打开和关闭。
        return await asyncio.to_thread(evidence.search_history, owner, session, query)
    return [read_tool_evidence, search_history]
