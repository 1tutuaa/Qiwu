"""主导购可以直接回答，也可以从同一张工具表中选择业务工具和专家工具。"""
from langgraph.graph import StateGraph, START
from ..agents.roles import build_expert_tools
from ..skills.catalog import skills_for_role
from ..context.compaction import build_compactor
from ..agents.search_agent import build_search_agent
from ..agents.trade_agent import build_trade_agent
from .state import GraphState
from .model_node import build_main_node
from .tool_batch import add_tool_nodes


def build_graph(model, tools, events, checkpointer=None, execution=None):
    search_graph = build_search_agent(model, tools, events, execution)
    trade_graph = build_trade_agent(model, tools, events, execution)
    directory, skill_tools = skills_for_role("main")
    main_tools = [*tools, *skill_tools, *build_expert_tools(search_graph, trade_graph, execution)]
    builder = StateGraph(GraphState)
    builder.add_node("compact", build_compactor(model, main_tools, execution, directory))
    builder.add_node("model", build_main_node(model, main_tools, execution, directory))
    builder.add_edge(START, "compact")
    builder.add_conditional_edges("compact", lambda state: "compact" if state["compact_again"] else "model",
                                  ["compact", "model"])
    add_tool_nodes(builder, main_tools, events, execution, next_node="compact")
    return builder.compile(checkpointer=checkpointer)
