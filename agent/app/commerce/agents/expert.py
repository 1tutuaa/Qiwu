"""每次委派使用私有消息历史。子图检查点由父图的 SqliteSaver 继承。"""
from operator import add
from typing import Annotated

from langgraph.graph import StateGraph, MessagesState, START

from ..context.expert_compaction import build_expert_compactor
from ..graph.model_step import model_step
from ..graph.state import IndexedToolResult
from ..graph.tool_batch import add_tool_nodes
from ..skills.catalog import skills_for_role


class ExpertState(MessagesState):
    # 每个专家任务独立保存正文，恢复沿用检查点；与主导购采用同一保护机制。
    active_skills: dict[str, str]
    # 压缩只记录模型看见的视图；messages 仍保存整份工作历史。
    folded_tools: dict[str, str]
    progress_summary: dict
    summary_end: int
    batch_archive: str
    compact_again: bool
    compact_stop: str
    partial: bool
    cart: dict | None
    buyer_text: str
    turn_clock: str | None
    tool_results: Annotated[list[IndexedToolResult], add]
    steps: int
    observations: list
    stalled: bool
    run_id: str
    dispatch_id: str


def compile_expert(role, model, allowed, events, execution):
    step_limit = 4
    directory, skill_tools = skills_for_role(role)
    tools = [*allowed, *skill_tools]

    async def model_node(state):
        return await model_step(state, role, tools, execution, model.reply,
                                step_limit=step_limit, skill_directory=directory)

    graph = StateGraph(ExpertState)
    graph.add_node("compact", build_expert_compactor(model, role, tools, execution, directory, step_limit=step_limit))
    graph.add_node("model", model_node)
    graph.add_edge(START, "compact")
    graph.add_conditional_edges("compact", lambda state: "compact" if state["compact_again"] else "model",
                                ["compact", "model"])
    add_tool_nodes(graph, tools, events, execution, next_node="compact", expert=True)
    return graph.compile()
