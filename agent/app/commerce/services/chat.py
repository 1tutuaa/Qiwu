"""会话用例：鉴权、串行执行、图恢复和结果同步；HTTP 编码由 api 负责。"""
import asyncio
import json
from langchain_core.messages import messages_from_dict
from ..errors import BusinessError
from ..persistence.checkpoints import open_conversation
from ..tools.registry import build_tools
from .presentation import visible_history
from .runtime import Runtime
from ..persistence.runs import RunLedger
from ..persistence.evidence import ToolEvidence
from .session_list import list_browser_sessions


class ChatService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    def transcript(self, state, owner, session):
        # 页面读取历史原话；摘要和旧工具引用只改变模型上下文。每个归档都是完整轮次。
        result = []
        if refs := state.values.get("history_archives"):
            evidence = ToolEvidence(self.runtime.store)
            for ref in refs:
                archived = json.loads(evidence.payload(owner, session, ref))
                result.extend(visible_history(messages_from_dict(archived["messages"])))
        result.extend(visible_history(state.values.get("messages", [])))
        if getattr(state, "next", ()) and state.values.get("run_id"):
            # 专家卡已落盘但父图还没汇合时，刷新也能恢复。只关联当前 run 真正生成的卡。
            ids = RunLedger(self.runtime.store).prepared_actions(state.values["run_id"], owner, session)
            if ids:
                if not result or result[-1]["role"] != "assistant":
                    result.append({"role": "assistant", "text": ""})
                result[-1].setdefault("action_ids", []).extend(ids)
        # 工具记录决定卡片归属；业务表决定此刻是否仍能确认。相同卡 ID 即使被再次返回，也只展示一次。
        if any("action_ids" in message for message in result):
            cards = self.runtime.store.session_cards(session, owner)
            shown = set()
            for message in result:
                ids = message.pop("action_ids", [])
                if ids:
                    # 同一购物袋也可从其他窗口准备。只补取在本轮历史中出现的本账号购物袋卡。
                    for i in ids:
                        if i not in cards and i not in shown:
                            other = self.runtime.store.find(i, owner)
                            if other and other["session_id"] != session and other["payload"].get("cartRevision"):
                                cards[i] = other
                    message["actions"] = [cards.pop(i) for i in dict.fromkeys(ids) if i in cards]
                    shown.update(ids)
        return result

    async def sessions(self, authorization):
        gateway = self.runtime.gateway(authorization)
        try:
            owner = str((await gateway.me())["userId"])
            return {"sessions": await list_browser_sessions(self.runtime.store, owner)}
        finally:
            await gateway.close()

    async def session(self, identifier, authorization):
        g = self.runtime.gateway(authorization)
        try:
            owner = str((await g.me())["userId"])
            async with self.runtime.locks[identifier]:
                async with open_conversation(self.runtime.model, [], [], self.runtime.store, owner, identifier) as conversation:
                    state = await conversation.sync_receipts()
                    return {
                        "messages": self.transcript(state, owner, identifier),
                        "pending_actions": self.runtime.store.pending(identifier, owner),
                        "resumable": bool(state.next),
                    }
        finally:
            await g.close()

    def chat_result(self, state, owner, identifier):
        history = self.transcript(state, owner, identifier)
        last = next((m for m in reversed(history) if m["role"] == "assistant"), {})
        return {
            "text": last.get("text", ""), "messages": history,
            "session_id": identifier, "sources": last.get("sources", []),
            "steps": last.get("steps", []), "resumable": bool(state.next),
            "pending_actions": self.runtime.store.pending(identifier, owner),
            "run_id": state.values.get("run_id"),
            "usage": RunLedger(self.runtime.store).summary(state.values.get("run_id"),owner,identifier),
        }

    async def run_chat(self, identifier, message, authorization, cart=None):
        g = self.runtime.gateway(authorization)
        try:
            owner = str((await g.me())["userId"])
            # 先核验归属，再按用户计数。同一账号的所有窗口共用额度。
            self.runtime.store.session(identifier, owner)
            await self.runtime.rate_limiter.check(owner)
            async with self.runtime.admission.enter(self.runtime.locks[identifier]):
                evidence, events = [], []
                tools = build_tools(
                    g, self.runtime.knowledge, self.runtime.store, owner, identifier, evidence,
                    catalog=self.runtime.catalog, external_tools=self.runtime.tavily.tools,
                )
                async with open_conversation(self.runtime.model, tools, events, self.runtime.store, owner, identifier,
                                             self.runtime.config) as conversation:
                    state = await conversation.sync_receipts()
                    if message is not None and state.next:
                        raise BusinessError("RECOVERY_REQUIRED", "上一轮尚未完成，请先点击继续上次回答，或开启新对话")
                    if message is not None or state.next:
                        try:
                            async with asyncio.timeout(180):
                                state = await conversation.run(message, cart)
                        except BusinessError:
                            raise
                        except Exception:
                            # 不回显网关地址、凭据或模型原始错误；保留 checkpoint 供显式恢复。
                            raise BusinessError("MODEL_UNAVAILABLE", "回答暂未完成，请点击继续上次回答；已生成的确认卡仍可查看") from None
                    # 恢复后的引用也从 ToolMessage 读取，不能依赖本请求内存中的 evidence 列表。
                    return self.chat_result(state, owner, identifier)
        finally:
            await g.close()
    #2.
    async def stream_chat(self, identifier, message, authorization, cart=None):
        #2.1检查的是 前端请求带来的 Authorization 登录凭证有没有按约定传过来
        g = self.runtime.gateway(authorization)
        try:
            # 在 SSE 响应头发出前鉴权，登录失效与越权仍返回正常 401/403。
            #2.1真正确认用户的身份
            owner = str((await g.me())["userId"])
            #2.1会话的校验，当前会话是否属于当前用户
            self.runtime.store.session(identifier, owner)
            # 必须在创建 StreamingResponse 前检查，超限才能返回 HTTP 429。
            # 恢复入口也经过这里；进入 produce 后不再重复计数。
            await self.runtime.rate_limiter.check(owner)
        except BaseException:
            await g.close()
            raise
        #2.执行入口
        async def produce(queue):
            try:
                await queue.put({"event": "status", "data": {"phase": "queued"}})
                async with self.runtime.admission.enter(self.runtime.locks[identifier]):
                    evidence, events = [], []
                    #3构建工具
                    tools = build_tools(g, self.runtime.knowledge, self.runtime.store, owner, identifier, evidence,
                                        catalog=self.runtime.catalog, external_tools=self.runtime.tavily.tools)
                    async with open_conversation(self.runtime.model, tools, events, self.runtime.store, owner, identifier,
                                                 self.runtime.config) as conversation:
                        state = await conversation.sync_receipts()
                        if message is not None and state.next:
                            raise BusinessError("RECOVERY_REQUIRED", "上一轮尚未完成，请先继续上次回答，或开启新对话")
                        if message is not None or state.next:
                            # 超时与断连会退出 astream，释放会话锁；已完成检查点供显式恢复。
                            async with asyncio.timeout(180):
                                async for event in conversation.stream(message, cart):
                                    await queue.put(event)
                            state = await conversation.sync_receipts()
                        # done 只在图执行及业务回执同步完成后发出，前端以此替换临时显示。
                        await queue.put({"event": "done", "data": self.chat_result(state, owner, identifier)})
            except BusinessError as error:
                await queue.put({"event": "error", "data": {"code": error.code, "message": error.message}})
            except Exception:
                await queue.put({"event": "error", "data": {
                    "code": "MODEL_UNAVAILABLE", "message": "回答暂未完成，请读取会话状态后重试或继续上次回答",
                }})
            # CancelledError 不走这行，避免取消时阻塞在已经无人读取的队列上。
            await queue.put(None)

        return produce, g.close
