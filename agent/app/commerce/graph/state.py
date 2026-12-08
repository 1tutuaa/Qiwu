"""主导购的图状态，以及主图和专家共用的工具结果类型。"""
from operator import add
from typing import Annotated

from langchain_core.messages import ToolMessage
from langgraph.graph import MessagesState


# 同批工具按模型请求中的序号汇合。后发先完成的工具仍保留原来的位置。
IndexedToolResult = tuple[int, ToolMessage]


class GraphState(MessagesState):
    # 按名称保存已激活正文；随会话检查点持久化，新一轮不清空，压缩节点不改写。
    active_skills: dict[str, str]
    # 本轮开始时的账号偏好与北京时间。检查点保留快照，恢复时继续同一轮。
    turn_preferences: list[dict[str, str]]
    cart: dict | None
    turn_clock: str
    history_summary: dict
    history_archives: list[str]
    archived_tools: dict[str, str]
    compact_again: bool
    tool_results: Annotated[list[IndexedToolResult], add]
    run_id: str
    observations: list
    stalled: bool
    steps: int
    # 已写入会话的业务回执 ID，避免 DONE 重试或消息裁剪后重复插入回执。
    receipts: list[str]
