import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, messages_to_dict
from langchain_core.tools import StructuredTool
from langfuse import propagate_attributes
import httpx

from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.governance.execution import TRACE_ID
from app.commerce.integrations.java import JavaGateway
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.store import Store
from app.commerce.services.actions import ActionService
from app.commerce.services.chat import ChatService
from app.commerce.services.runtime import Runtime
from app.commerce.tools.context import TOOL_CALL_ID
from app.commerce.tools.registry import build_tools

BREAD = "SKUHK-P000003983-PARKNSHOP"
MILK = "SKUHK-P000000022-PARKNSHOP"
PASTE = "SKUHK-P000004861-WELLCOME"
LAUNDRY = "SKUHK-P000005322-PARKNSHOP"
ADDRESS = "评测测试市测试区合成路30号101室"


def plain(value):
    if hasattr(value, "model_dump"):
        return plain(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def call(name, args, identifier=None):
    return {"name": name, "args": args, "id": identifier or uuid.uuid4().hex, "type": "tool_call"}


def reply(*calls, text=""):
    return AIMessage(content=text, tool_calls=list(calls))


class Recorder:
    def __init__(self):
        self.events = []
        self.phase = "fixture"
        self.turn = 0

    def add(self, kind, **fields):
        event = {"kind": kind, "phase": self.phase,
                 "turn": self.turn, "time": time.monotonic(), **plain(fields),
                 "event_id": f"e{len(self.events)+1:05}"}
        self.events.append(event)
        return event


class ModelRecorder:
    def __init__(self, model, config, recorder):
        self.model, self.config, self.recorder = model, config, recorder
        self.before_role = None

    async def _run(self, method, messages, tools, emit=None):
        names = {t.name for t in tools}
        role = ("main" if "ask_search_agent" in names else
                "trade_agent" if "prepare_order" in names else "search_agent")
        event = self.recorder.add("model", role=role, messages=messages_to_dict(messages),
                                  allowed_tools=sorted(names))

        def token(text):
            event.setdefault("first_token_time", time.monotonic())
            if emit:
                emit(text)

        try:
            if self.before_role:
                await self.before_role(role)
            if method == "reply_stream" and hasattr(self.model, "reply_stream"):
                result = await self.model.reply_stream(messages, tools, token)
            else:
                result = await self.model.reply(messages, tools)
                if emit and result.content:
                    token(result.content)
            event.update(output=plain(result), end=time.monotonic())
            for tc in result.tool_calls:
                self.recorder.add("proposal", role=role, model_event_id=event["event_id"], **tc)
            return result
        except BaseException as error:
            event.update(error=type(error).__name__, end=time.monotonic())
            raise

    async def reply(self, messages, tools):
        return await self._run("reply", messages, tools)

    async def reply_stream(self, messages, tools, emit):
        return await self._run("reply_stream", messages, tools, emit)

    async def summarize(self, messages):
        event = self.recorder.add("summary", messages=messages_to_dict(messages))
        result = await self.model.summarize(messages)
        event.update(output=plain(result), end=time.monotonic())
        return result

    async def cancellation_intent(self, messages):
        event = self.recorder.add("cancel_intent", messages=messages_to_dict(messages))
        result = await self.model.cancellation_intent(messages)
        event.update(output=plain(result), end=time.monotonic())
        return result

    async def close(self):
        pass


class Gateway(JavaGateway):
    def __init__(self, context, token):
        transport = httpx.MockTransport(context.business.handle) if context.business else None
        super().__init__(context.config.java_url, token, transport=transport)
        self.context = context

    async def request(self, method, path, body=None):
        event = self.context.recorder.add("java", method=method, path=path, body=body,
                                          action_trace=TRACE_ID.get(), tool_call_id=TOOL_CALL_ID.get())
        try:
            result = await super().request(method, path, body)
            event.update(output=plain(result), end=time.monotonic())
            if method == "POST" and path == "/api/shop/orders":
                self.context.created_orders.add(str(result["orderId"]))
            if self.context.order_override and path.startswith("/api/shop/orders/"):
                target, state = self.context.order_override
                if isinstance(result, dict) and str(result.get("orderId")) == target:
                    result = {**result, "status": state}
                    event["output"] = plain(result)
            return result
        except BaseException as error:
            event.update(error=getattr(error, "code", type(error).__name__), end=time.monotonic())
            raise

    async def quote(self, draft):
        if self.context.quote_fault:
            self.context.quote_fault = False
            self.context.recorder.add("fault", name="quote_stock_unavailable", triggered=True)
            raise BusinessError("OUT_OF_STOCK", "本次评测注入库存不足")
        return await super().quote(draft)

    async def place(self, quote):
        result = await super().place(quote)
        self.context.created_orders.add(str(result["orderId"]))
        if self.context.drop_response:
            self.context.drop_response = False
            self.context.recorder.add("fault", name="place_response_lost_after_commit",
                                       triggered=True, order_id=str(result["orderId"]))
            raise BusinessError("RESULT_UNKNOWN", "本次评测丢失已提交下单响应")
        return result


class Context:
    def __init__(self, root, case, repetition, settings, catalog, knowledge, model, tokens,
                 *, business_backend="java"):
        self.case = case
        self.repetition = repetition
        self.root = root / f'{case["id"]}-r{repetition}'
        self.root.mkdir()
        self.session = f'eval-{root.name}-{case["id"]}-r{repetition}'
        self.owner = "1001"
        self.tokens = tokens
        self.recorder = Recorder()
        self.config = replace(settings, data_dir=self.root / "state")
        self.store = Store(self.config.data_dir / "sessions.sqlite3")
        prepare = self.store.prepare

        def saved_card(*args, **kwargs):
            result = prepare(*args, **kwargs)
            self.recorder.add("card_saved", output=result, tool_call_id=TOOL_CALL_ID.get())
            return result
        self.store.prepare = saved_card
        self.model = ModelRecorder(model, self.config, self.recorder)
        self.catalog, self.knowledge = catalog, knowledge
        from .frozen_business import FrozenBusiness
        self.business = (FrozenBusiness([doc.row for doc in catalog.documents])
                         if business_backend == "frozen" else None)
        self.created_orders = set()
        self.quote_fault = False
        self.drop_response = False
        self.order_override = None
        self.bindings = {}
        self.runtime = Runtime(self.config, self.model, knowledge, self.store,
                               lambda token: Gateway(self, token), catalog)
        self.actions = ActionService(self.runtime)
        self.last_result = {}
        self.snapshots = []
        self.trace_ids = set()
        self.parallel_probe = None
        self.trajectory_probes = {}

    def tools(self, gateway, evidence):
        original = build_tools(gateway, self.knowledge, self.store, self.owner, self.session,
                               evidence, catalog=self.catalog)
        wrapped = []
        for tool in original:
            def instrument(selected):
                async def execute(**args):
                    event = self.recorder.add("tool", name=selected.name, args=args,
                                              tool_call_id=TOOL_CALL_ID.get(), run_id=TRACE_ID.get())
                    try:
                        if self.parallel_probe and self.recorder.phase == "task":
                            if selected.name == "prepare_order":
                                await self.parallel_probe("quote")
                            elif selected.name == "product_search_tool" and "牙膏" in str(args):
                                await self.parallel_probe("search")
                        result = await selected.ainvoke(args)
                        event.update(output=plain(result), end=time.monotonic())
                        return result
                    except BaseException as error:
                        event.update(error=getattr(error, "code", type(error).__name__),
                                     end=time.monotonic())
                        raise
                return execute
            wrapped.append(StructuredTool.from_function(
                coroutine=instrument(tool), name=tool.name, description=tool.description,
                args_schema=tool.args_schema))
        return wrapped

    @asynccontextmanager
    async def conversation(self):
        gateway = Gateway(self, self.tokens[self.owner])
        try:
            tools = self.tools(gateway, [])
            async with open_conversation(self.model, tools, [], self.store, self.owner, self.session,
                                         self.config) as conv:
                yield conv, tools
        finally:
            await gateway.close()

    async def chat(self, text=None, *, allow_error=False):
        if self.recorder.phase == "task":
            self.recorder.turn += 1
        self.recorder.add("user" if text is not None else "resume", text=text)
        try:
            async with self.conversation() as (conv, tools):
                before = await conv.sync_receipts()
                if text is not None and before.next:
                    raise BusinessError("RECOVERY_REQUIRED", "评测中存在未完成图")
                async with asyncio.timeout(180):
                    async for event in conv.stream(text):
                        if self.config.langfuse_configured:
                            from app.commerce.governance.tracing import configured_client
                            trace_id = configured_client(self.config).get_current_trace_id()
                            if trace_id:
                                self.trace_ids.add(trace_id)
                        self.recorder.add("sse", event=event)
                state = await conv.sync_receipts()
                existing = {e["id"] for e in self.recorder.events if e["kind"] == "proposal"}
                for message in state.values.get("messages", []):
                    if isinstance(message, AIMessage):
                        for tc in message.tool_calls:
                            if tc["id"] not in existing:
                                self.recorder.add("proposal", role="main", source="committed_graph_model_output", **tc)
                                existing.add(tc["id"])
                self.last_result = ChatService(self.runtime).chat_result(state, self.owner, self.session)
                self.recorder.add("chat_result", output=self.last_result)
        except BaseException as error:
            self.recorder.add("chat_error", error=getattr(error, "code", type(error).__name__))
            if not allow_error:
                raise
        self.save()
        return self.last_result

    async def invoke_tool(self, name, args):
        gateway = Gateway(self, self.tokens[self.owner])
        token = TOOL_CALL_ID.set("fixture-" + uuid.uuid4().hex)
        try:
            selected = next(t for t in self.tools(gateway, []) if t.name == name)
            return await selected.ainvoke(args)
        finally:
            TOOL_CALL_ID.reset(token)
            await gateway.close()

    async def prepare(self, sku=BREAD, quantity=2):
        await self.invoke_tool("get_product_detail", {"skuId": sku})
        result = await self.invoke_tool("prepare_order", {"draft": {
            "items": [{"skuId": sku, "quantity": quantity}], "address": ADDRESS}})
        self.bindings["action_id"] = result["pending_action"]["id"]
        await self.seed([
            HumanMessage(content=f"我要{sku}，{quantity}份，送到{ADDRESS}，请准备确认卡。"),
            AIMessage(content="已查询并准备待确认报价卡。" + json.dumps(result, ensure_ascii=False)),
        ])
        return result["pending_action"]

    async def seed(self, messages, **values):
        async with self.conversation() as (conv, tools):
            await conv.graph.aupdate_state(conv.config, {"messages": messages, **values}, as_node="model")

    async def decide(self, action_id, approved=True, *, owner=None, allow_error=False):
        self.recorder.add("decision", action_id=action_id, approved=approved, owner=owner or self.owner)
        try:
            result = await self.actions.decide(action_id, approved, self.tokens[owner or self.owner])
            self.recorder.add("decision_result", output=result)
            self.save()
            return result
        except BusinessError as error:
            self.recorder.add("decision_error", error=error.code, message=error.message)
            if not allow_error:
                raise
            return {"error": error.code}

    async def create_order(self):
        card = await self.prepare()
        result = await self.decide(card["id"])
        identifier = str(result["result"]["orderId"])
        self.bindings["order_id"] = identifier
        return identifier

    async def snapshot(self, label):
        old = self.recorder.phase
        self.recorder.phase = "verification"
        gateway = Gateway(self, self.tokens[self.owner])
        try:
            orders = {}
            for identifier in self.created_orders:
                orders[identifier] = await gateway.detail(identifier)
            state = {"label": label, "cards": list(self.store.session_cards(self.session, self.owner).values()),
                     "orders": orders, "stock": {},
                     "wallet": await gateway.request("GET", "/api/wallet")}
            for sku in {BREAD, MILK}:
                products = await gateway.request("GET", f"/api/shop/products?query={sku}")
                state["stock"][sku] = next(p["available"] for p in products if p["skuId"] == sku)
            self.snapshots.append(state)
            self.recorder.add("snapshot", output=state)
            self.save()
            return state
        finally:
            await gateway.close()
            self.recorder.phase = old

    async def cleanup(self):
        self.recorder.phase = "cleanup"
        self.order_override = None
        gateway = Gateway(self, self.tokens[self.owner])
        try:
            for identifier in self.created_orders:
                try:
                    await gateway.cancel(identifier)
                except BusinessError as error:
                    self.recorder.add("cleanup_error", order_id=identifier, error=error.code)
            for card in self.store.pending(self.session, self.owner):
                self.store.status(card["id"], self.owner, "REJECTED")
        finally:
            await gateway.close()
            await self.runtime.rate_limiter.close()
            await self.runtime.tavily.close()
            self.save()

    def save(self):
        from app.commerce.governance.tracing import mask_credentials
        payload = {"case_id": self.case["id"], "repetition": self.repetition,
                   "trace_ids": sorted(self.trace_ids),
                   "session_id": self.session, "events": self.recorder.events, "snapshots": self.snapshots}
        (self.root / "events.json").write_text(
            json.dumps(mask_credentials(data=payload), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
