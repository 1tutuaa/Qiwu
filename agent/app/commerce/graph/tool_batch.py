"""同一批工具先并发执行，再按模型请求的顺序汇合。主图与专家子图共用。"""
import json
from functools import partial

from langgraph.types import Send, Overwrite
from langgraph.config import get_stream_writer

from ..agents.roles import EXPERT_ROLES
from ..agents.results import result_message
from ..governance.loop import observe
from ..context.skills import loaded_skill
from ..catalog.display import current_turn_products, merge_products, message_products
from .history import buyer_turns, current_preferences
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
    for index, message in sorted(state["tool_results"], key=lambda item: item[0]):
        call = calls[index]
        if skill := loaded_skill(message):
            active_skills[skill["skill"]] = skill["instructions"]
        presentation = (message.artifact or {}).get("presentation")
        if presentation and presentation.get("cards") and execution:
            # 等待其他工具或中断期间，买家可能已经处理了卡片。
            presentation = {**presentation, "cards": [execution.store.get(card["id"], execution.owner)
                                                      for card in presentation["cards"]]}
            original_ref = (message.artifact or {}).get("evidence_ref")
            message = result_message(call, presentation)
            if original_ref:
                message.artifact["evidence_ref"] = original_ref
        if incoming := message_products(message):
            has_products = True
            products = merge_products(products, incoming)
            # 同一工具再次命中旧商品时，也按页面编号返回这个子集。
            incoming_skus = {product["skuId"] for product in incoming}
            numbered = [product for product in products if product["skuId"] in incoming_skus]
            # 编号写进将被检查点保存的工具消息，模型直接读原有工具结果，
            # 不增加额外上下文注入或查询工具。专家局部编号在父图重新分配。
            if presentation is not None:
                presentation = {**presentation, "products": numbered}
                artifact = message.artifact or {}
                message = result_message(call, presentation)
                message.artifact = {**artifact, **message.artifact}
            else:
                data = {**json.loads(message.content), "products": numbered}
                message = message.model_copy(update={"content": json.dumps(data, ensure_ascii=False)})
        if presentation is None:
            facts = json.loads(message.content)
            ref = (message.artifact or {}).get("evidence_ref")
            if execution and call["name"] in {"tavily_search", "tavily_extract"} and ref and facts.get("evidence_ref") == ref:
                # 长网页的模型视图可能只有引用。回读正文后再判重，避免时间变化导致引用变化。
                facts = json.loads(execution.evidence.payload(execution.owner, execution.session, ref))
        else:
            # 用实际商品、规则和卡片判断是否重复查询，专家总结的措辞可以变化。
            facts = {key: presentation.get(key) for key in ("products", "evidence", "cards", "error")}
        history, repeated = observe(history, call["name"], call["args"], facts)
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
