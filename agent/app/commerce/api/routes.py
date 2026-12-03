"""HTTP 边界：验证请求、调用用例、选择 JSON/SSE 响应。"""
from fastapi import APIRouter, Header
from fastapi.responses import StreamingResponse
from .schemas import ChatRequest, Decision, CartQuoteRequest
from ..services.cart import CartRevision, cart_action_id, prepare_cart
from .sse import event_stream
from ..services.chat import ChatService
from ..services.actions import ActionService
from ..services.runtime import Runtime


def build_router(runtime: Runtime):
    router = APIRouter(prefix="/shop-agent")
    chat_service, actions = ChatService(runtime), ActionService(runtime)

    @router.get("/health")
    async def health():
        return {
            "status": "ok", "framework": "langgraph",
            "persistence": "langgraph_sqlite_checkpointer", "streaming": "sse",
            "model_configured": runtime.config.chat_configured,
            "chat_rate_limit": {"enabled": runtime.config.chat_rate_limit_enabled,
                                "window_seconds": runtime.config.chat_rate_window_seconds,
                                "max_requests": runtime.config.chat_rate_limit},
            "external_search": {"provider": "tavily", "status": runtime.tavily.status,
                                "tools": [tool.name for tool in runtime.tavily.tools]},
            "tracing": {"provider": "langfuse", "configured": runtime.config.langfuse_configured},
            "retrieval_mode": runtime.knowledge.mode,
            "passages": len(runtime.knowledge.passages),
            "retrieval_notice": getattr(runtime.knowledge, "degraded_reason", None),
            "product_search": {"strategy": "bm25_vector_rrf", "skus": len(runtime.catalog.documents),
                               "vector_mode": runtime.catalog.vector.mode,
                               "embedding_source": runtime.catalog.vector.embedding_source,
                               "vector_notice": runtime.catalog.vector.degraded_reason,
                               "reranker_configured": runtime.catalog.reranker is not None},
        }

    @router.get("/cart/{revision}")
    async def cart_quote_status(revision: CartRevision, authorization: str | None = Header(default=None)):
        gateway = runtime.gateway(authorization)
        try:
            owner = str((await gateway.me())["userId"])
            return {"action": runtime.store.find(cart_action_id(owner, revision), owner)}
        finally:
            await gateway.close()

    @router.post("/cart/quote")
    async def cart_quote(body: CartQuoteRequest, authorization: str | None = Header(default=None)):
        gateway = runtime.gateway(authorization)
        try:
            owner = str((await gateway.me())["userId"])
            runtime.store.session(body.session_id, owner)
            return await prepare_cart(gateway, runtime.store, owner, body.session_id,
                                      body.cart.model_dump(), body.address)
        finally:
            await gateway.close()

    @router.get("/sessions")
    async def sessions(authorization: str | None = Header(default=None)):
        return await chat_service.sessions(authorization)

    @router.get("/sessions/{identifier}")
    async def session(identifier: str, authorization: str | None = Header(default=None)):
        return await chat_service.session(identifier, authorization)

    @router.post("/chat")
    async def chat(body: ChatRequest, authorization: str | None = Header(default=None)):
        return await chat_service.run_chat(body.session_id, body.message, authorization, body.cart.model_dump() if body.cart else None)

    @router.post("/sessions/{identifier}/resume")
    async def resume(identifier: str, authorization: str | None = Header(default=None)):
        """按已保存的下一跳恢复；不用客户端重发历史或失败轮次的工具参数。"""
        return await chat_service.run_chat(identifier, None, authorization)
    #2.
    async def stream_response(identifier, message, authorization, cart=None):
        # 在响应头发出前完成鉴权。业务层只提供事件生产者，不依赖 FastAPI。
        #进行会话前的校验
        produce, close = await chat_service.stream_chat(identifier, message, authorization, cart)
        return StreamingResponse(
            #真正执行入口
            event_stream(produce, close), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
    #2.agent模型的主调用入口，发一段话会从这个api进入
    @router.post("/chat/stream")
    async def chat_stream(body: ChatRequest, authorization: str | None = Header(default=None)):
        return await stream_response(body.session_id, body.message, authorization, body.cart.model_dump() if body.cart else None)

    @router.post("/sessions/{identifier}/resume/stream")
    async def resume_stream(identifier: str, authorization: str | None = Header(default=None)):
        return await stream_response(identifier, None, authorization)

#确认卡片的api，用户点击确认卡片就会调用这个api
    @router.post("/actions/{identifier}/decision")
    async def decide(identifier: str, body: Decision, authorization: str | None = Header(default=None)):
        return await actions.decide(identifier, body.approved, authorization, body.cart_revision)

    return router
