"""每个应用实例共享的依赖与并发控制；所有入口使用同一组会话锁。"""
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable
from ..config import Config
from ..models.chat import ChatModel
from ..catalog.search import ProductSearch
from ..rag.index import KnowledgeIndex
from ..persistence.store import Store
from ..integrations.java import JavaGateway
from ..errors import BusinessError
from ..governance.admission import Admission
from ..governance.rate_limit import UserRateLimiter
from ..tools.tavily import TavilyTools


# 1.2
@dataclass
class Runtime:
    config: Config
    model: ChatModel
    knowledge: KnowledgeIndex
    store: Store
    gateway_factory: Callable[[str], JavaGateway]
    catalog: ProductSearch
    locks: defaultdict[str, asyncio.Lock] = field(default_factory=lambda: defaultdict(asyncio.Lock))
    model_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    admission: Admission = field(init=False)
    tavily: TavilyTools = field(init=False)
    rate_limiter: UserRateLimiter = field(init=False)

    def __post_init__(self):
        self.admission = Admission(self.model_slots, self.config.queue_limit, self.config.queue_timeout)
        self.tavily = TavilyTools(self.config)
        self.rate_limiter = UserRateLimiter(self.config)

    def gateway(self, auth):
        if not auth or not auth.startswith("Bearer "):
            raise BusinessError("UNAUTHORIZED", "请先登录栖物商城")

        #创建客户端把auth作为每次请求的请求头
        return self.gateway_factory(auth)
