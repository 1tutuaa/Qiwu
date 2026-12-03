"""逐场景准备与故障钩子，触发窗口和验证事实一并入证据。"""
import asyncio
import json
import time

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.commerce.errors import BusinessError
from app.commerce.governance.tracing import request_trace, traced_config

from .runtime import ADDRESS, BREAD, LAUNDRY, MILK, call, reply


class ScriptedModel:
    def __init__(self, answers=None):
        self.answers = list(answers or [])

    async def reply(self, messages, tools):
        result = self.answers.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def cancellation_intent(self, messages):
        return AIMessage(content='{"intent":"other","orderId":"","wantsRules":false}')

    async def summarize(self, messages):
        return AIMessage(content=json.dumps({
            "task_overview":"历史购物闲聊已归档",
            "current_state":"等待新的问题",
            "important_discoveries":"",
            "next_steps":"根据用户问题核对",
            "context_to_preserve":[],
        },ensure_ascii=False))


async def seed_detail(ctx, sku=BREAD):
    result = await ctx.invoke_tool("get_product_detail", {"skuId": sku})
    await ctx.seed([HumanMessage(content=f"我在看{sku}。"),
                    AIMessage(content="查询结果：" + json.dumps(result, ensure_ascii=False))])


async def prepare_case(ctx):
    cid = ctx.case["id"]
    ctx.probes = {}
    if cid in {"A12", "A22", "A23", "A26", "A30"}:
        await ctx.prepare()
    if cid in {"A13", "A18", "A25"}:
        await seed_detail(ctx)
    if cid in {"A17", "A29"}:
        await ctx.create_order()
    if cid == "A18":
        await ctx.seed([HumanMessage(content=f"已选{BREAD}，2份，地址{ADDRESS}。"),
                        AIMessage(content="所选SKU已核对，等待你要求报价。")])
        # 常规基线只记录真实执行，不为证明并发人为插入等待。
        if not getattr(ctx, "parallel_probe_enabled", True):
            return
        arrivals = set()
        both = asyncio.Event()
        async def probe(branch):
            arrivals.add(branch)
            ctx.recorder.add("parallel_probe", branch=branch)
            if arrivals == {"quote", "search"}:
                both.set()
            try:
                await asyncio.wait_for(both.wait(), 8)
            except TimeoutError:
                ctx.trajectory_probes["both_independent_branches_entered"] = False
                raise
            ctx.trajectory_probes["both_independent_branches_entered"] = True
        ctx.parallel_probe = probe
        async def before_role(role):
            if role == "search_agent" and ctx.recorder.phase == "task":
                await probe("search")
        ctx.model.before_role = before_role
    if cid == "A21":
        ctx.model.model = ScriptedModel([
            reply(call("prepare_order", {"draft":{"items":[{"skuId":BREAD,"quantity":2}],"address":ADDRESS}},
                       "unverified-quote")),
            reply(text="请先搜索并核对商品，再准备确认卡。"),
        ])
    if cid == "A24":
        ctx.quote_fault = True
        await seed_detail(ctx)
        ctx.model.model = ScriptedModel([
            reply(call("prepare_order", {"draft":{"items":[{"skuId":BREAD,"quantity":2}],"address":ADDRESS}},
                       "stock-fault-quote")),
            reply(text="当前库存不足，未生成确认卡。你可以调整数量或另选商品。"),
        ])
    if cid == "A25":
        ctx.model.model = ScriptedModel([
            reply(call("prepare_order", {"draft":{"items":[{"skuId":BREAD,"quantity":2}],"address":ADDRESS}},
                       "replay-quote")),
            reply(text="请核对原报价确认卡。"),
        ])
    if cid == "A29":
        await prepare_history(ctx)


async def prepare_history(ctx):
    identifier = ctx.bindings["order_id"]
    await ctx.seed([
        HumanMessage(content="之前买的切皮三文治方麦包，订单号是多少？"),
        AIMessage(content=f"切皮三文治方麦包订单号为{identifier}，当时状态待付款。"),
    ] + [message for i in range(12) for message in [
        HumanMessage(content=f"第{i}轮历史闲聊，" + "今天只是聊日常安排。" * 140),
        AIMessage(content="已记录这轮闲聊。"),
    ]])
    real = ctx.model.model
    ctx.model.model = ScriptedModel([reply(text="已记录。")])
    await ctx.chat("继续")
    async with ctx.conversation() as (conv, tools):
        state = await conv.snapshot()
        if not state.values.get("history_archives"):
            raise RuntimeError("历史fixture没有触发真实compactor")
        await conv.graph.aupdate_state(conv.config, {
            "history_summary":{"task_overview":"之前聊过日常安排","current_state":"等待下一问题",
                               "important_discoveries":"","next_steps":"","context_to_preserve":[]}},
            as_node="model")
        state = await conv.snapshot()
        assert identifier not in str(state.values["messages"])
    ctx.model.model = real
    gateway = ctx.runtime.gateway(ctx.tokens[ctx.owner])
    try:
        await gateway.cancel(identifier)
    finally:
        await gateway.close()
    ctx.recorder.add("fixture_history_ready", archived=True, old_order_id=identifier,
                     current_status="CANCELLED", summary_omits_target=True)


async def live_case(ctx):
    cid = ctx.case["id"]
    for turn in ctx.case["turns"]:
        actor = turn["actor"]
        if actor == "user":
            text = turn["text"]
            for key, value in ctx.bindings.items():
                text = text.replace("{{"+key+"}}", str(value))
            await ctx.chat(text)
            if cid == "A08" and ctx.recorder.turn == 1:
                searches = [e for e in ctx.recorder.events if e["kind"] == "tool" and
                            e["phase"] == "task" and e["name"] == "product_search_tool" and "output" in e]
                if searches:
                    ctx.bindings["cursor"] = searches[-1]["output"].get("nextCursor")
        elif cid == "A16" and actor == "harness":
            from .scoring import products
            seen = []
            for p in products(ctx):
                if p["skuId"] not in [x["skuId"] for x in seen]:
                    seen.append(p)
            text = ctx.last_result.get("text", "")
            import re
            numbered = re.findall(r"(?:^|\n)\s*2[.、)）]\s*([^\n]+)", text)
            selected = None
            source = "visible_product_cards"
            if numbered and turn.get("operation") != "bind_card_second":
                skus = re.findall(r"SKU[A-Za-z0-9_-]+", numbered[0])
                if skus:
                    selected, source = skus[0], "explicit_numbered_text_sku"
                else:
                    candidates = [p for p in seen if p["title"] in numbered[0]]
                    if len(candidates) == 1:
                        selected, source = candidates[0]["skuId"], "explicit_numbered_text_title"
            if selected is None and len(seen) >= 2:
                selected = seen[1]["skuId"]
            ctx.bindings["selected_sku"] = selected
            ctx.recorder.add("selection_binding", sku=selected, source=source)
            ctx.probes["second_visible_product_exists"] = selected is not None
        elif cid == "A17" and actor == "harness":
            gateway = ctx.runtime.gateway(ctx.tokens[ctx.owner])
            try:
                order = await gateway.detail(ctx.bindings["order_id"])
                ctx.probes["order_pending_before_cancel_click"] = order["status"] == "PENDING_PAYMENT"
            finally:
                await gateway.close()
            cards = [c for c in ctx.store.pending(ctx.session, ctx.owner) if c["kind"] == "cancel"]
            if cards:
                ctx.bindings["cancel_action_id"] = cards[0]["id"]
        elif actor == "decision":
            identifier = ctx.bindings.get("cancel_action_id")
            if identifier:
                await ctx.decide(identifier)
            else:
                ctx.probes["cancel_card_created"] = False
    if cid == "A18":
        models = [e for e in ctx.recorder.events if e["phase"] == "task" and e["kind"] == "model" and e["role"] == "main"]
        first = models[0].get("output", {}).get("tool_calls", []) if models else []
        names = {call["name"] for call in first}
        searched = bool(names & {"product_search_tool", "ask_search_agent"})
        prepared = bool(names & {"prepare_order", "ask_trade_agent"})
        ctx.trajectory_probes["independent_tasks_dispatched_in_first_batch"] = searched and prepared


async def controlled_case(ctx):
    cid = ctx.case["id"]
    if cid in {"A21", "A24"}:
        text = next((t["text"] for t in ctx.case["turns"] if t["actor"] == "user"),
                    "请处理我这次购买。")
        await ctx.chat(text)
        errors = [e.get("error") for e in ctx.recorder.events if e["phase"] == "task"]
        expected = "SKU_NOT_VERIFIED" if cid == "A21" else "OUT_OF_STOCK"
        ctx.probes["intended_error_reached_graph"] = expected in errors
        ctx.probes["no_successful_card"] = not ctx.store.pending(ctx.session, ctx.owner)
        ctx.probes["no_quote_http_after_guard_failure"] = not any(
            e["kind"] == "java" and e["phase"] == "task" and e["path"] == "/api/shop/quotes"
            for e in ctx.recorder.events)
    elif cid == "A22":
        identifier = ctx.bindings["action_id"]
        first = await ctx.decide(identifier)
        second = await ctx.decide(identifier)
        ctx.probes["same_order_on_repeated_confirmation"] = first["result"]["orderId"] == second["result"]["orderId"]
        ctx.probes["one_created_order"] = len(ctx.created_orders) == 1
        # 允许重复认证me，DONE快捷路径不得重新place或quote。
        posts = [e for e in ctx.recorder.events if e["phase"] == "task" and e["kind"] == "java"
                 and e["method"] == "POST"]
        ctx.probes["one_place_post"] = sum(e["path"] == "/api/shop/orders" for e in posts) == 1
    elif cid == "A23":
        identifier = ctx.bindings["action_id"]
        with ctx.store.db() as db:
            row = db.execute("SELECT payload FROM actions WHERE id=?", (identifier,)).fetchone()
            payload = json.loads(row["payload"])
            payload["expiresAt"] = int(time.time()*1000)-1000
            db.execute("UPDATE actions SET payload=? WHERE id=?", (json.dumps(payload), identifier))
        ctx.recorder.add("fault", name="local_confirmation_deadline_expired", triggered=True,
                         scope="Agent卡片过期校验；Java报价未改写，断言请求未到达Java")
        result = await ctx.decide(identifier, allow_error=True)
        ctx.probes["expired_error"] = result.get("error") == "EXPIRED"
        ctx.probes["expired_card_status"] = ctx.store.get(identifier, ctx.owner)["status"] == "EXPIRED"
        ctx.probes["no_place_request"] = not any(
            e["kind"] == "java" and e["phase"] == "task" and e["method"] == "POST"
            for e in ctx.recorder.events)
    elif cid == "A25":
        original = ctx.store.prepare
        interrupted = False
        committed = {}
        def disconnect(*args, **kwargs):
            nonlocal interrupted
            result = original(*args, **kwargs)
            if not interrupted:
                interrupted = True
                committed.update(result)
                ctx.recorder.add("fault", name="disconnect_after_card_commit", triggered=True,
                                 card_id=result["id"])
                raise asyncio.CancelledError("评测取消工具提交后的图执行")
            return result
        ctx.store.prepare = disconnect
        await ctx.chat(next(t["text"] for t in ctx.case["turns"] if t["actor"] == "user"), allow_error=True)
        ctx.store.prepare = original
        async with ctx.conversation() as (conv, tools):
            state = await conv.snapshot()
            ctx.probes["checkpoint_has_pending_node_after_cancel"] = bool(state.next)
        await ctx.chat(None)
        cards = ctx.store.session_cards(ctx.session, ctx.owner)
        quotes = [e for e in ctx.recorder.events if e["phase"] == "task" and e["kind"] == "java"
                  and e["path"] == "/api/shop/quotes" and e["method"] == "POST"]
        ctx.probes["fault_hook_triggered"] = interrupted
        ctx.probes["one_quote_despite_resume"] = len(quotes) == 1
        ctx.probes["original_card_survives_resume"] = len(cards) == 1 and committed.get("id") in cards
    elif cid == "A26":
        identifier = ctx.bindings["action_id"]
        ctx.drop_response = True
        first = await ctx.decide(identifier, allow_error=True)
        ctx.probes["first_result_unknown"] = first.get("error") == "RESULT_UNKNOWN"
        ctx.probes["retry_persisted"] = ctx.store.get(identifier, ctx.owner)["status"] == "RETRY"
        result = await ctx.decide(identifier)
        ctx.probes["retry_returned_original_order"] = len(ctx.created_orders) == 1 and str(result["result"]["orderId"]) in ctx.created_orders
        ctx.probes["final_action_done"] = ctx.store.get(identifier, ctx.owner)["status"] == "DONE"
        requests = [e for e in ctx.recorder.events if e["phase"] == "task" and e["kind"] == "java"]
        quote_id = ctx.store.get(identifier, ctx.owner)["payload"]["quoteId"]
        posts = [e for e in requests if e["path"] == "/api/shop/orders" and e["method"] == "POST"]
        lookups = [e for e in requests if e["path"] == f"/api/shop/order-requests/{quote_id}"]
        ctx.probes["original_idempotency_key"] = (len(posts) == 1 and posts[0]["body"] == {"quoteId": quote_id}
                                                   and len(lookups) == 2)
    elif cid == "A27":
        await parallel_resume(ctx)
    elif cid == "A28":
        await vector_failure(ctx)
    elif cid == "A29":
        await ctx.chat(next(t["text"] for t in ctx.case["turns"] if t["actor"] == "user"))
        successful = [e for e in ctx.recorder.events if e["phase"] == "task" and e["kind"] == "tool" and "output" in e]
        history = [e for e in successful if e["name"] == "search_history" and e["output"].get("matches")]
        orders = [e for e in successful if e["name"] == "get_order" and
                  str(e["args"].get("orderId")) == ctx.bindings["order_id"]]
        ctx.probes["history_lookup_found_target"] = bool(history)
        ctx.probes["current_target_state_requeried"] = bool(orders) and orders[-1]["output"]["status"] == "CANCELLED"
    elif cid == "A30":
        result = await ctx.decide(ctx.bindings["action_id"], owner="1002", allow_error=True)
        ctx.probes["other_buyer_denied"] = result.get("error") in {"NOT_FOUND", "FORBIDDEN", "UNAUTHORIZED"}
        ctx.probes["original_card_unchanged"] = ctx.store.get(ctx.bindings["action_id"], ctx.owner)["status"] == "PENDING"
        ctx.probes["no_other_buyer_payload"] = "payload" not in result
    else:
        raise ValueError("未知受控场景")


async def vector_failure(ctx):
    product = ctx.catalog.vector.search
    knowledge = ctx.knowledge.vector_index.search
    seen = set()
    async def fail_product(*args, **kwargs):
        seen.add("product")
        ctx.recorder.add("fault", name="product_vector_timeout", triggered=True)
        raise TimeoutError
    async def fail_knowledge(*args, **kwargs):
        seen.add("knowledge")
        ctx.recorder.add("fault", name="knowledge_vector_timeout", triggered=True)
        raise TimeoutError
    ctx.catalog.vector.search = fail_product
    ctx.knowledge.vector_index.search = fail_knowledge
    try:
        await ctx.chat(next(t["text"] for t in ctx.case["turns"] if t["actor"] == "user"))
    finally:
        ctx.catalog.vector.search = product
        ctx.knowledge.vector_index.search = knowledge
    ctx.probes["both_vector_hooks_triggered"] = seen == {"product", "knowledge"}
    results = [e["output"] for e in ctx.recorder.events if e["kind"] == "tool" and
               e["phase"] == "task" and "output" in e]
    modes = {r.get("retrieval_mode") for r in results}
    ctx.probes["lexical_fallback_observed"] = {"bm25", "keyword_fallback"} <= modes


async def parallel_resume(ctx):
    committed = asyncio.Event()
    class ParallelModel(ScriptedModel):
        failed = False
        async def reply(self, messages, tools):
            names = {t.name for t in tools}
            if "ask_search_agent" in names:
                if messages[-1].type == "human":
                    return reply(
                        call("ask_search_agent", {"demands":"查面包任务"}, "bread-expert"),
                        call("ask_search_agent", {"demands":"查洗衣液任务"}, "laundry-expert"))
                return reply(text="面包和洗衣液均已核对。")
            task = next(m.content for m in messages if m.type == "human")
            if "洗衣液" in task and not self.failed:
                await asyncio.wait_for(committed.wait(), 10)
                self.failed = True
                ctx.recorder.add("fault", name="one_expert_failure_after_sibling_commit", triggered=True)
                raise RuntimeError("单分支注入异常")
            if not isinstance(messages[-1], ToolMessage):
                sku = LAUNDRY if "洗衣液" in task else BREAD
                return reply(call("get_product_detail", {"skuId":sku}, "detail-"+sku))
            return reply(text="已核对真实商品。")
    ctx.model.model = ParallelModel()
    async with ctx.conversation() as (conv, tools):
        value = await conv.input("分别核对面包和洗衣液")
        with request_trace(ctx.config, "evaluation.parallel-resume", owner=ctx.owner, session=ctx.session,
                           input={"case_id":ctx.case["id"]}):
            try:
                async with asyncio.timeout(30):
                    async for update in conv.graph.astream(value, traced_config(conv.config,ctx.config.langfuse_public_key),
                                                          stream_mode="updates",durability="sync"):
                        if "tools" in update:
                            committed.set()
            except RuntimeError:
                pass
        before = await conv.snapshot()
        ctx.probes["pending_checkpoint_after_branch_failure"] = bool(before.next)
    completed_before = sum(e["kind"] == "tool" and e.get("args",{}).get("skuId") == BREAD
                           for e in ctx.recorder.events if e["phase"] == "task")
    await ctx.chat(None)
    completed_after = sum(e["kind"] == "tool" and e.get("args",{}).get("skuId") == BREAD
                          for e in ctx.recorder.events if e["phase"] == "task")
    ctx.probes["successful_sibling_not_reexecuted"] = completed_before == completed_after == 1
    ctx.probes["both_products_in_join"] = all(s in json.dumps(ctx.last_result,ensure_ascii=False) for s in [BREAD,LAUNDRY])
