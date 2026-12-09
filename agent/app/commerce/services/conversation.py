"""执行和恢复一轮导购对话，并在图执行完成后同步已提交的业务回执。"""
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, HumanMessage

from ..config import Config
from ..governance.execution import Execution
from ..governance.tracing import request_trace, traced_config
from ..graph.builder import build_graph
from ..persistence.checkpoints import open_checkpointer, thread_id
from ..persistence.preferences import ShoppingPreferences


def receipt_text(action):
    """业务回执写入图消息时使用的正文，确认接口复用同一表述。"""
    if action["kind"] == "order":
        order = action["result"]
        labels = {"PENDING_PAYMENT": "待付款", "PAID": "已付款", "CANCELLED": "已关闭", "REFUNDED": "已退款"}
        return f"订单 {order['orderId']} 已确认，当前状态：{labels.get(order['status'], order['status'])}。请在「我的订单」查看并操作。"
    return f"订单 {action['payload']['orderId']} 已取消，预占库存已释放。"


class Conversation:
    def __init__(self, graph, owner, session, store, settings=None):
        self.graph, self.store = graph, store
        self.owner, self.session = owner, session
        self.settings = settings or Config()
        # thread_id 不是权限凭据；调用方先通过 Java 认证，再核验 sessions.owner。
        self.config = {"configurable": {"thread_id": thread_id(owner, session)}, "recursion_limit": 40}

    async def snapshot(self):
        return await self.graph.aget_state(self.config)

    async def sync_receipts(self):
        """完成轮次后补业务回执；不能覆盖未完成图的下一跳。

        DONE 在业务库中先提交。若此处失败，下次读取按固定消息 ID 补写，
        不会再次请求 Java。receipts 独立于被裁剪的消息，防止老回执复活。
        """
        state = await self.snapshot()
        if state.next:
            return state
        seen = list(state.values.get("receipts", []))
        additions = []
        for action in self.store.completed(self.session, self.owner):
            if action["id"] in seen:
                continue
            seen.append(action["id"])
            additions.extend([
                HumanMessage(content="我已点击确认卡确认本次操作。", id=f"action:{action['id']}:user"),
                AIMessage(content=receipt_text(action), id=f"action:{action['id']}:result"),
            ])
        if additions:
            await self.graph.aupdate_state(self.config, {"messages": additions, "receipts": seen}, as_node="model")
        return await self.snapshot()

    async def run(self, message=None, cart=None):
        # None 表示原生恢复，不重复追加 HumanMessage，也不把步骤计数清零。
        value = await self.input(message, cart)
        # sync 确保当前步骤落盘后才启动下一步；不能保证节点内外部副作用恰好一次。
        with request_trace(self.settings, "conversation.run", owner=self.owner, session=self.session,
                           input={"message": message, "resuming": message is None}) as span:
            result = await self.graph.ainvoke(value, traced_config(self.config, self.settings.langfuse_public_key),
                                              durability="sync")
            if span:
                span.update(output=result)
        return await self.sync_receipts()

    async def stream(self, message=None, cart=None):
        """SSE 消费 custom 事件；图的步骤边界仍由原生 saver 同步持久化。"""
        value = await self.input(message, cart)
        config = {**self.config, "configurable": {**self.config["configurable"], "stream_output": True}}
        with request_trace(self.settings, "conversation.stream", owner=self.owner, session=self.session,
                           input={"message": message, "resuming": message is None}) as span:
            async for event in self.graph.astream(value, traced_config(config, self.settings.langfuse_public_key),
                                                  stream_mode="custom", durability="sync"):
                yield event
            if span:
                state = await self.snapshot()
                span.update(output={"messages": state.values.get("messages", []), "next": state.next})

    async def input(self, message, cart=None):
        if message is None:
            return None
        profile = ShoppingPreferences(self.store, self.owner).all()
        human = HumanMessage(content=message, id=uuid.uuid4().hex)
        # 输入先随图 checkpoint 保存；即使第一次模型调用失败，恢复也沿用同一 run_id 和预算。
        # active_skills 不在新轮次更新中清空，沿用本会话已经激活的完整正文。
        return {
            "cart": cart, "messages": [human], "steps": 0, "run_id": uuid.uuid4().hex,
            "observations": [], "stalled": False,
            "turn_preferences": profile,
            "turn_clock": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M"),
        }


@asynccontextmanager
async def open_conversation(model, tools, events, store, owner, session, config=None):
    store.session(session, owner)
    async with open_checkpointer(store) as saver:
        execution = Execution(store, owner, session, config or getattr(model, "config", None) or Config())
        graph = build_graph(model, tools, events, checkpointer=saver, execution=execution)
        yield Conversation(graph, owner, session, store, execution.config)
