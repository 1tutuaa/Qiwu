"""通过真实父子图和 SQLite 验证委派、权限、回放和用户可见结果。"""
import asyncio
import json
import pytest
from langchain_core.messages import AIMessage
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.catalog import CatalogEvidence
from app.commerce.tools.registry import build_tools
from test_commerce import make_client, FakeModel, DRAFT, PRODUCT

AUTH = {"Authorization":"Bearer a"}
SESSION = "expert-test"


def call(name, arguments, identifier):
    return {"name":name, "args":arguments, "id":identifier, "type":"tool_call"}


def invoke(*calls):
    return AIMessage(content="", tool_calls=list(calls))


def assign(role, task, identifier):
    return call(f"ask_{role}", {"demands":task}, identifier)


class ScriptedModel(FakeModel):
    def __init__(self, answers):
        super().__init__(answers)
        self.seen = []

    async def reply(self, messages, tools):
        self.seen.append((messages, {tool.name for tool in tools}))
        reply = self.answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_main_keeps_skill_across_turns_and_deduplicates_reload(tmp_path):
    skill = {"name": "compare-products"}
    model = ScriptedModel([
        invoke(call("load_skill", skill, "first")),
        invoke(call("product_search_tool", {"query": "电饭煲"}, "search")),
        AIMessage(content="已完成比较。"),
        invoke(call("load_skill", skill, "second")),
        AIMessage(content="已再次核对。"),
    ])
    client, _, _ = make_client(tmp_path, model)
    for question in ["比较两款电饭煲", "再按容量比较"]:
        response = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": question})
        assert response.status_code == 200

    for messages, tools in model.seen:
        assert {"load_skill", "ask_search_agent", "product_search_tool"} <= tools
        assert "compare-products" in messages[0].content and "shopping-kit" in messages[0].content
        assert "资料未提供" not in messages[0].content

    def skill_results(index):
        return {m.tool_call_id: json.loads(m.content) for m in model.seen[index][0] if m.name == "load_skill"}

    from app.commerce.agents.skills import skills_for_role
    body = skills_for_role("main")[1][0].invoke(skill)["instructions"]
    for messages, _ in model.seen[1:]:
        protected, = [m for m in messages if m.name == "active_skills"]
        assert json.loads(protected.content.split("\n", 1)[1]) == {"compare-products": body}
        assert sum(m.content.count("资料未提供") for m in messages) == body.count("资料未提供")
    assert skill_results(3)["first"]["status"] == "active"
    assert skill_results(4)["second"]["status"] == "active"
    assert all("instructions" not in result for result in skill_results(4).values())


def test_dependent_experts_in_separate_rounds_resume_and_reuse_card(tmp_path):
    search, trade = "search_agent", "trade_agent"
    # 交易依赖搜索到的 SKU；主模型看到搜索结果后才派出交易任务。
    model = ScriptedModel([
        invoke(assign(search,"查电饭煲，最高300元", "one")),
        invoke(call("product_search_tool",{"query":"电饭煲"},"find"),
               call("search_shopping_knowledge",{"query":"小厨房电饭煲","category":"KITCHEN"},"guide")),
        AIMessage(content="SKU1001W 可供选择。"),
        invoke(assign(trade,"准备奶油白订单", "two")),
        invoke(call("prepare_order",{"draft":DRAFT},"quote")),
        RuntimeError("中断交易专家的返回步骤"),
    ])
    client, store, gateways = make_client(tmp_path, model)
    request = {"session_id":SESSION,"message":"预算300元左右，贵一点也可以。帮我挑电饭煲并准备我选的规格。"}
    assert client.post("/shop-agent/chat",json=request,headers=AUTH).status_code == 409
    card, = store.pending(SESSION, "1001")
    assert not gateways["Bearer a"].calls
    assert {"ask_search_agent", "ask_trade_agent", "prepare_order", "prepare_cancel"} <= model.seen[0][1]
    assert "prepare_order" not in model.seen[1][1] and "ask_search_agent" not in model.seen[1][1]
    assert "prepare_order" in model.seen[4][1]
    # 故意让主导购把预算改写成硬上限。两个专家都能逐字核对同一条原话，各自领取任务。
    for index, task in [(1, "查电饭煲，最高300元"), (4, "准备奶油白订单")]:
        inputs = model.seen[index][0]
        assert inputs[-1].name == "expert_task" and inputs[-1].content == task
        context = next(msg for msg in inputs if msg.name == "turn_context")
        assert json.loads(context.content.split("\n", 1)[1])["买家本轮原话"] == request["message"]

    resumed = ScriptedModel([AIMessage(content="已准备确认单"), AIMessage(content="请核对确认卡")])
    restarted, _, new_gateways = make_client(tmp_path, resumed)
    async def unexpected_quote(*args):
        raise AssertionError("恢复已完成的准备节点不应再次报价")
    new_gateways["Bearer a"].quote = unexpected_quote
    text = restarted.post(f"/shop-agent/sessions/{SESSION}/resume/stream",headers=AUTH,json={}).text
    assert "event: done" in text and "event: error" not in text
    from test_sse import frames
    assert any(event == "tool_end" and data["tool"] == trade and data["status"] == "ok" for event, data in frames(text))
    resumed_inputs = resumed.seen[0][0]
    context = next(msg for msg in resumed_inputs if msg.name == "turn_context")
    assert json.loads(context.content.split("\n", 1)[1])["买家本轮原话"] == request["message"]
    result = restarted.get(f"/shop-agent/sessions/{SESSION}",headers=AUTH).json()
    assert result["pending_actions"][0]["id"] == card["id"]
    assert [s["tool"] for s in result["messages"][-1]["steps"]] == [search, trade]
    assert result["messages"][-1]["sources"] and result["messages"][-1]["products"]
    assert [m["text"] for m in result["messages"]] == [request["message"], "请核对确认卡"]
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 1
        assert db.execute("SELECT count(DISTINCT run_id),count(*) FROM model_usage").fetchone()[:] == (1,8)


def test_search_expert_has_no_order_or_recursive_dispatch_capability(tmp_path):
    model = ScriptedModel([
        invoke(assign("search_agent","搜索商品","s")),
        invoke(call("prepare_order",{"draft":DRAFT},"illegal"), assign("trade_agent","代为准备","nested")),
        AIMessage(content="SKU999999"),
        AIMessage(content="请重新核对编号"),
    ])
    client, store, gateways = make_client(tmp_path, model)
    response = client.post("/shop-agent/chat",json={"session_id":SESSION,"message":"找商品"},headers=AUTH)
    assert response.status_code == 200
    assert not response.json()["pending_actions"] and not gateways["Bearer a"].calls
    assert not ({"prepare_order","list_my_orders","ask_search_agent"} & model.seen[1][1])
    assert '"status": "unverified"' in model.seen[-1][0][-1].content
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_new_product_from_expert_search_scopes_quote_to_new_target(tmp_path):
    # 第二条买家消息只描述用途，具体类型由模型选择。真实工具、父子图和报价均参与。
    model = ScriptedModel([
        invoke(call("product_search_tool", {"query": "毛巾", "productType": "毛巾", "maxPriceCents": 1999}, "towel")),
        AIMessage(content="已查询。"),
        invoke(assign("search_agent", "挑选做饭用品", "pick")),
        invoke(call("product_search_tool", {"query": "电饭煲", "productType": "电饭煲"}, "cook")),
        AIMessage(content="SKU1001W"), AIMessage(content="推荐 SKU1001W。"),
        invoke(assign("trade_agent", "准备已选商品报价", "trade")),
        invoke(call("prepare_order", {"draft": DRAFT}, "quote")),
        AIMessage(content="已报价"), AIMessage(content="请确认。"),
    ])
    client, store, _ = make_client(tmp_path, model)
    for message in ("找毛巾，价格低于20元", "接下来想在宿舍煮米饭", "选 SKU1001W，一台，寄测试收货地址一号楼"):
        response = client.post("/shop-agent/chat", json={"session_id": SESSION, "message": message}, headers=AUTH)
        assert response.status_code == 200, response.text
    card, = store.pending(SESSION, "1001")
    assert card["payload"]["totalCents"] > 2000

@pytest.mark.asyncio
async def test_parallel_dispatch_resumes_only_failed_branch_and_joins_in_call_order(tmp_path):
    search_started, trade_started, trade_committed = (asyncio.Event() for _ in range(3))

    class ConcurrentModel(FakeModel):
        async def reply(self, messages, tools):
            names = {t.name for t in tools}
            if "ask_search_agent" in names:
                return invoke(assign("search_agent", "推荐收纳盒", "pick"), assign("trade_agent", "准备已选商品的报价", "buy"))
            if "prepare_order" in names:
                trade_started.set()
                await search_started.wait()
                if messages[-1].type == "tool":
                    return AIMessage(content="报价已准备")
                return invoke(call("prepare_order", {"draft": DRAFT}, "quote"))
            search_started.set()
            await trade_started.wait()
            await trade_committed.wait()
            raise RuntimeError("搜索分支中断")

    model = ConcurrentModel()
    client, store, gateways = make_client(tmp_path, model)
    CatalogEvidence(store).remember("1001", SESSION, [PRODUCT])
    runtime = client.app.state.runtime
    tools = build_tools(gateways["Bearer a"], runtime.knowledge, store, "1001", SESSION, [], catalog=runtime.catalog)
    async with open_conversation(model, tools, [], store, "1001", SESSION) as chat:
        value = await chat.input("推荐收纳盒，并为之前选定的电饭煲准备确认卡")
        async with asyncio.timeout(8):
            with pytest.raises(RuntimeError, match="搜索分支中断"):
                async for update in chat.graph.astream(value, chat.config, stream_mode="updates", durability="sync"):
                    if "tools" in update:
                        trade_committed.set()
    original, = store.pending(SESSION, "1001")
    store.status(original["id"], "1001", "REJECTED")
    resumed = ScriptedModel([AIMessage(content="已完成搜索"), AIMessage(content="请核对两项结果")])
    async with open_conversation(resumed, tools, [], store, "1001", SESSION) as chat:
        await chat.run(None)
    assert len(resumed.seen) == 2 and "prepare_order" not in resumed.seen[0][1]
    joined = [m for m in resumed.seen[-1][0] if m.type == "tool"]
    batch = next(m for m in resumed.seen[-1][0] if m.type == "ai" and len(m.tool_calls) == 2)
    assert [m.tool_call_id for m in joined] == [c["id"] for c in batch.tool_calls]
    assert joined[1].artifact["presentation"]["cards"][0]["id"] == original["id"]
    assert joined[1].artifact["presentation"]["cards"][0]["status"] == "REJECTED"
    assert not store.pending(SESSION, "1001")

def test_order_lookup_and_expert_overlap_and_join_once(tmp_path):
    read_started, expert_started = asyncio.Event(), asyncio.Event()
    joined = []

    class MixedModel(FakeModel):
        async def reply(self, messages, tools):
            names = {tool.name for tool in tools}
            if "ask_search_agent" in names:
                if messages[-1].type == "human":
                    return invoke(assign("search_agent", "推荐收纳盒", "pick"), call("list_my_orders", {}, "orders"))
                joined.append([m for m in messages if m.type == "tool"])
                return AIMessage(content="订单和推荐都已返回")
            expert_started.set()
            await asyncio.wait_for(read_started.wait(), 3)
            return AIMessage(content="收纳盒选购建议")

    client, _, gateways = make_client(tmp_path, MixedModel())

    async def orders():
        read_started.set()
        await asyncio.wait_for(expert_started.wait(), 3)
        return [{"orderId": "12345"}]

    gateways["Bearer a"].mine = orders
    response = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "查订单，同时推荐收纳盒"})
    assert response.status_code == 200, response.text
    replies, = joined
    assert len({m.tool_call_id for m in replies}) == 2
    assert replies[0].artifact["presentation"]["agent"] == "search_agent"
    assert replies[1].name == "list_my_orders"
    assert "12345" in replies[1].content


def test_main_can_answer_without_delegating(tmp_path):
    model = ScriptedModel([AIMessage(content="收到")])
    client, _, _ = make_client(tmp_path, model)
    result = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "你好"})
    assert result.is_success and len(model.seen) == 1
    names = model.seen[0][1]
    assert {"prepare_order", "prepare_cancel", "get_product_detail", "product_search_tool", "list_my_orders"} <= names
    assert {"ask_search_agent", "ask_trade_agent"} <= names


def test_cancel_receipt_does_not_hide_sibling_search_result():
    from app.commerce.agents.results import result_message
    from app.commerce.graph.cancellation import cancellation_result

    search = assign("search_agent", "查电饭煲", "s")
    trade = assign("trade_agent", "准备取消卡", "t")
    def result(agent, summary, cards):
        return {"agent": agent, "summary": summary, "products": [], "evidence": [], "cards": cards}
    card = {"id": "c", "kind": "cancel", "payload": {"orderId": "123"}, "status": "PENDING"}
    messages = [invoke(trade, search),
                result_message(trade, result("trade_agent", "订单已取消", [card])),
                result_message(search, result("search_agent", "目录查到电饭煲", []))]
    text = cancellation_result(messages)
    assert "确认取消" in text and "订单已取消" not in text and "目录查到电饭煲" in text


def test_two_order_queries_run_together_and_return_in_request_order(tmp_path):
    # 列表查询等详情返回，详情也要等列表启动。串行执行会超时。
    list_started, detail_finished = asyncio.Event(), asyncio.Event()
    model = ScriptedModel([
        invoke(call("list_my_orders", {}, "list"), call("get_order", {"orderId": "12345"}, "detail")),
        AIMessage(content="两项查询已完成"),
    ])
    client, _, gateways = make_client(tmp_path, model)

    async def orders():
        list_started.set()
        await asyncio.wait_for(detail_finished.wait(), 3)
        return [{"orderId": "12345"}]

    async def detail(identifier):
        await asyncio.wait_for(list_started.wait(), 3)
        detail_finished.set()
        return {"orderId": identifier, "status": "PAID"}

    gateway = gateways["Bearer a"]
    gateway.mine, gateway.detail = orders, detail
    response = client.post("/shop-agent/chat", headers=AUTH,
                           json={"session_id": SESSION, "message": "查我的订单列表，同时核对订单12345"})
    assert response.status_code == 200, response.text
    results = [message for message in model.seen[-1][0] if message.type == "tool"]
    assert [message.name for message in results] == ["list_my_orders", "get_order"]
    assert "12345" in results[0].content and "PAID" in results[1].content


@pytest.mark.parametrize("use_expert", [False, True], ids=["main", "search-expert"])
def test_search_price_must_come_from_buyer_even_if_assignment_says_otherwise(tmp_path, use_expert):
    wrong = invoke(call("product_search_tool", {"query": "电饭煲", "maxPriceCents": 350000}, "wrong-price"))
    correct = invoke(call("product_search_tool", {"query": "电饭煲", "maxPriceCents": 300000}, "buyer-price"))
    replies = [wrong, correct, AIMessage(content="已核对价格")]
    if use_expert:
        replies.insert(0, invoke(assign("search_agent", "查电饭煲，最多3500元", "delegate")))
        replies.append(AIMessage(content="已核对专家结论"))
    model = ScriptedModel(replies)
    client, _, _ = make_client(tmp_path, model)
    response = client.post("/shop-agent/chat", headers=AUTH,
                           json={"session_id": SESSION, "message": "找电饭煲，单件最多3000元。"})
    assert response.is_success
    wrong_reply = next(m for messages, _ in model.seen for m in messages
                       if m.type == "tool" and m.tool_call_id == "wrong-price")
    assert json.loads(wrong_reply.content)["error"] == "PRICE_SOURCE"
    ok = next(m for messages, _ in model.seen for m in messages
              if m.type == "tool" and m.tool_call_id == "buyer-price")
    assert json.loads(ok.content)["appliedSearch"]["maxPriceCents"] == 300000
