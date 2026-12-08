"""应用装配：创建依赖、挂载路由、管理生命周期；不处理具体业务。"""
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from .skills.catalog import discover_skills
from .config import Config
from .errors import BusinessError
from .integrations.java import JavaGateway, renewal_headers
from .models.chat import ChatModel
from .rag.index import KnowledgeIndex
from .catalog.search import ProductSearch
from .persistence.store import Store
from .services.runtime import Runtime
from .tools.web_search import build_web_tools
from .api.routes import build_router
from .governance.tracing import flush_traces

#创建服务框架app
def create_app(config=None, model=None, knowledge=None, gateway_factory=None, catalog=None):
    # 测试可注入模型、知识库和网关；不需要修改正式依赖或启动外部服务。
    #1.1创建所需要的配置
    discover_skills()  # 预热进程内的目录缓存，主导购和专家按需读取正文。
    config = config or Config.load()
    store = Store(config.data_dir / "sessions.sqlite3")
    model = model or ChatModel(config)
    knowledge = knowledge or KnowledgeIndex(config)
    #1.2Agent 服务运行时共用的“资源包”：把配置、模型、知识库、数据库，以及并发控制对象放在一起，供业务代码使用。
    catalog = catalog or ProductSearch(config)
    runtime = Runtime(config, model, knowledge, store,
                      gateway_factory or (lambda token: JavaGateway(config.java_url, token)), catalog)

    #生命周期管理，yield之前是运行前，yield之后是运行结束后执行的
    @asynccontextmanager
    async def lifespan(app):
        warmup = None
        try:
            await runtime.tavily.start()
            runtime.web_tools = build_web_tools(runtime.tavily)
            await knowledge.start()
            if catalog.vector.has_local and len(catalog.documents) > 1000:
                # 大目录首次编码期间仍提供当前商品的关键词检索。
                catalog.vector.degraded_reason = "index_building"
                warmup = asyncio.create_task(catalog.start())
            else:
                await catalog.start()
            yield
        finally:
            if warmup is not None:
                warmup.cancel()
                with suppress(asyncio.CancelledError):
                    await warmup
            try:
                await knowledge.close()
            finally:
                try:
                    await catalog.close()
                finally:
                    try:
                        await model.close()
                    finally:
                        try:
                            await flush_traces(config)
                        finally:
                            try:
                                await runtime.tavily.close()
                            finally:
                                await runtime.rate_limiter.close()

    api = FastAPI(title="栖物商城导购 Agent", lifespan=lifespan)
    @api.middleware("http")
    async def forward_renewal(request, call_next):
        # SSE 在发响应头之前执行 me()，同一规则也覆盖普通 JSON 请求。
        headers = {}
        marker = renewal_headers.set(headers)
        try:
            response = await call_next(request)
            if response.status_code != 401:
                response.headers.update(headers)
            return response
        finally:
            renewal_headers.reset(marker)

    api.state.store = store
    api.state.runtime = runtime
    #接收异常
    @api.exception_handler(BusinessError)
    async def business_error(request: Request, error: BusinessError):
        status = 401 if error.code == "UNAUTHORIZED" else 403 if error.code == "FORBIDDEN" else 409
        if error.code in {"AGENT_BUSY", "QUEUE_TIMEOUT", "RATE_LIMITED", "CHAT_RATE_LIMITED"}:
            status = 429
        if error.code == "CHAT_RATE_LIMIT_UNAVAILABLE":
            status = 503
        content = {"code": error.code, "message": error.message}
        if error.retry_after is not None:
            content["retry_after"] = error.retry_after
        headers = {"Retry-After": str(error.retry_after or 2)} if status == 429 else None
        return JSONResponse(status_code=status, content=content, headers=headers)
    #1.3构建api路由框架
    api.include_router(build_router(runtime))
    return api
