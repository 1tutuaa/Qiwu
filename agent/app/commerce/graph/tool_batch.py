"""同一批工具先并发执行，再按模型请求的顺序汇合。主图与专家子图共用。"""
from functools import partial

from langgraph.types import Send, Overwrite
from langgraph.config import get_stream_writer

from ..agents.roles import EXPERT_ROLES
from ..agents.results import update_presentation
from ..governance.loop import message_facts, observe
from ..skills.activation import loaded_skill
from ..catalog.display import current_turn_products, message_products, number_tool_products
from ..context.model_input import buyer_turns, current_preferences
from .tool_node import build_tools_node


def route_tools(state):
    """每个独立调用交给一个 tools 任务。LangGraph 并发执行并分别保存进度。"""
    calls = state["messages"][-1].tool_calls
    if not calls:
        return "__end__"

    groups = []
    preference_writes = []
    skipped = []
    expert_count = 0
    ordinary_count = 0
    for index, call in enumerate(calls):
        name = call["name"]
        if name in EXPERT_ROLES:
            expert_count += 1
            over_limit = expert_count > 3
        else:
            ordinary_count += 1
            over_limit = ordinary_count > 8

        if over_limit or state.get("stalled"):
            skipped.append(index)
        elif name == "update_preference":
            # 同批可能先记住、再更改同一项偏好。写偏好的先后次序有业务含义。
            preference_writes.append(index)
        else:
            groups.append([index])

    if preference_writes:
        groups.append(preference_writes)
    # Send 的输入也会进入检查点。只带本批参数和校验所需的本轮资料。
    turns = buyer_turns(state["messages"])
    start = turns[-1] if turns else len(state["messages"])
    turn = state["messages"][start:]
    if state.get("dispatch_id"):
        # 子图里的第一条消息是分工说明，验价要用父图交来的原话。
        buyer_text = state.get("buyer_text", "")
    else:
        buyer_text = turn[0].content if turn else ""
    context = {
        "request_id": state["messages"][-1].id,
        "run_id": state.get("run_id", "direct-test"),
        "dispatch_id": state.get("dispatch_id"),
        "turn_clock": state.get("turn_clock"),
        "buyer_text": buyer_text,
        "cart": state.get("cart"),
        "preferences": current_preferences(state.get("turn_preferences", []), turn),
    }
    jobs = []
    for indexes in groups:
        work = [(index, calls[index]) for index in indexes]
        jobs.append(Send("tools", {**context, "work": work}))
    if skipped:
        rejected = [(index, calls[index]) for index in skipped]
        jobs.append(Send("tools", {**context, "work": rejected, "skip": True}))
    return jobs


def collect_tools(state, *, execution, expert=False):
    """模型、SSE 和历史回放共用调用顺序，即使后发起的查询先完成。"""
    messages = []
    # 同轮可以查询多批：已有商品保持位置，新 SKU 追加，下一用户轮重新编号。
    products = current_turn_products(state["messages"])
    has_products = False
    # 在汇合节点按请求顺序写入，避免并行工具各自覆盖同一个字典。
    active_skills = dict(state.get("active_skills", {}))
    history = state.get("observations", [])
    stalled = state.get("stalled", False)
    calls = state["messages"][-1].tool_calls
    read_evidence = partial(execution.evidence.payload, execution.owner, execution.session) if execution else None
    for call_index, message in sorted(state["tool_results"], key=lambda item: item[0]):
        call = calls[call_index]
        if skill := loaded_skill(message):
            active_skills[skill["skill"]] = skill["instructions"]
        presentation = (message.artifact or {}).get("presentation")
        if presentation and presentation.get("cards") and execution:
            # 等待其他工具或中断期间，买家可能已经处理了卡片。
            cards = [execution.store.get(card["id"], execution.owner) for card in presentation["cards"]]
            message = update_presentation(call, message, cards=cards)
        if incoming := message_products(message):
            has_products = True
            message, products = number_tool_products(call, message, products, incoming)
        history, repeated = observe(
            history, call["name"], call["args"], message_facts(message),
            evidence_ref=(message.artifact or {}).get("evidence_ref"), read_evidence=read_evidence,
        )
        stalled = stalled or repeated
        messages.append(message)
    if has_products and not expert:
        # 整批只发布一次当前轮的有序清单。重复发送/恢复时前端按 SKU 合并，
        # 仍是同一顺序；专家私有查询不直接向页面发布商品。
        get_stream_writer()({"event": "products", "data": products})
    return {"messages": messages, "observations": history, "stalled": stalled,
            "active_skills": active_skills,
            "tool_results": Overwrite([])}


def add_tool_nodes(graph, tools, events, execution, *, next_node, expert=False):
    graph.add_node("tools", build_tools_node(tools, events, execution, expert=expert))
    graph.add_node("collect_tools", partial(collect_tools, execution=execution, expert=expert))
    graph.add_conditional_edges("model", route_tools, ["tools", "__end__"])
    graph.add_edge("tools", "collect_tools")
    graph.add_edge("collect_tools", next_node)
