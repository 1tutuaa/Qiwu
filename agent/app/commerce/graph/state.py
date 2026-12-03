"""主导购的图状态。每批工具先分别保存结果，汇合节点再写入消息历史。"""
from operator import add
from typing import Annotated
from langgraph.graph import MessagesState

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
    tool_results: Annotated[list, add]
    run_id: str
    observations: list
    stalled: bool
    steps: int
    # 已写入会话的业务回执 ID，避免 DONE 重试或消息裁剪后重复插入回执。
    receipts: list[str]
