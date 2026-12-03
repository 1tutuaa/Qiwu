"""确认操作用例：卡片状态机、Java 幂等写入、回执恢复。"""
import time
from ..errors import BusinessError
from ..persistence.checkpoints import open_conversation, receipt_text
from .runtime import Runtime
from ..governance.execution import TRACE_ID
from ..governance.tracing import request_trace
from ..persistence.runs import RunLedger


class ActionService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def decide(self, identifier, approved, authorization, cart_revision=None):
        g = self.runtime.gateway(authorization)
        try:
            owner = str((await g.me())["userId"])
            action = self.runtime.store.get(identifier, owner)
            async with self.runtime.locks[action["session_id"]]:
                action = self.runtime.store.get(identifier, owner)
                if (approved and action["status"] == "PENDING" and action["payload"].get("cartRevision")
                        and action["payload"]["cartRevision"] != cart_revision):
                    raise BusinessError("CART_CHANGED", "购物袋已变化，请用当前购物袋重新报价。")
                if action["status"] == "DONE":
                    # 业务已成功但 checkpoint 回执写入失败时，只补消息，不重复请求 Java。
                    async with open_conversation(self.runtime.model, [], [], self.runtime.store, owner, action["session_id"]) as conversation:
                        await conversation.sync_receipts()
                    return {**action, "text": receipt_text(action)}
                if action["status"] == "REJECTED":
                    return action
                if not approved:
                    if action["status"] == "RETRY":
                        raise BusinessError(
                            "RESULT_UNKNOWN",
                            "该操作已发送但结果待确认，请先重试查询结果",
                        )
                    self.runtime.store.status(identifier, owner, "REJECTED")
                    return self.runtime.store.get(identifier, owner)
                if (
                    action["status"] == "PENDING"
                    and time.time() * 1000 >= action["expiresAt"]
                ):
                    self.runtime.store.status(identifier, owner, "EXPIRED")
                    raise BusinessError("EXPIRED", "确认卡已过期，请重新生成")
                if action["status"] not in {"PENDING", "RETRY"}:
                    raise BusinessError("INVALID_ACTION", "确认卡已失效，请重新生成")
                # 先持久化“可能已发出”，进程在 HTTP 提交后崩溃也只能使用原操作恢复。
                self.runtime.store.status(identifier, owner, "RETRY")
                try:
                    with request_trace(self.runtime.config, "action.confirm", owner=owner,
                                       session=action["session_id"],
                                       input={"action_id": identifier, "kind": action["kind"], "approved": approved}) as span:
                        result = await self.execute(g,action,identifier)
                        if span:
                            span.update(output=result)
                except BusinessError as error:
                    if error.code not in {
                        "RESULT_UNKNOWN",
                        "UNAUTHORIZED",
                        "DEPENDENCY_UNAVAILABLE",
                        "RATE_LIMITED",
                    }:
                        self.runtime.store.status(
                            identifier,
                            owner,
                            "FAILED",
                            {"code": error.code, "message": error.message},
                        )
                    raise
                self.runtime.store.status(identifier, owner, "DONE", result)
                async with open_conversation(self.runtime.model, [], [], self.runtime.store, owner, action["session_id"]) as conversation:
                    await conversation.sync_receipts()
                completed = self.runtime.store.get(identifier, owner)
                return {**completed, "text": receipt_text(completed)}
        finally:
            await g.close()

    async def execute(self, gateway, action, identifier):
        """确认卡 ID 关联准备工具、实际 Java 请求与订单回执；不记录地址或令牌。"""
        trace=TRACE_ID.set(identifier);started=time.monotonic();result=None;status="ok";code=""
        try:
            if action["kind"] == "order": return_value = await gateway.place(action["payload"])
            else:
                target = action["payload"]["orderId"]
                return_value = await gateway.cancel(target)
                if str(return_value.get("orderId")) != str(target) or return_value.get("status") != "CANCELLED":
                    raise BusinessError("RESULT_UNKNOWN", "尚未收到这笔订单的取消回执，请重试核对。")
            result=return_value
            return result
        except BaseException as error:
            status="error";code=getattr(error,"code",type(error).__name__)
            raise
        finally:
            TRACE_ID.reset(trace)
            RunLedger(self.runtime.store).event(identifier,"decision",action["kind"],status,int((time.monotonic()-started)*1000),
                action_id=identifier,order_id=(result or {}).get("orderId",action["payload"].get("orderId")),code=code)
