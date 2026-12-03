"""按已鉴权的用户限流。每个通过检查的 HTTP 聊天请求占一次窗口额度。"""
import asyncio
import math
import uuid
from pathlib import Path

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from ..errors import BusinessError


SLIDING_WINDOW = Path(__file__).with_name("sliding_window.lua").read_text(encoding="utf-8")


class UserRateLimiter:
    def __init__(self, config):
        self.enabled = config.chat_rate_limit_enabled
        self.window_ms = config.chat_rate_window_seconds * 1000
        self.limit = config.chat_rate_limit
        self.timeout = config.redis_timeout
        if self.window_ms <= 0 or self.limit <= 0:
            raise ValueError("聊天限流窗口和次数必须为正整数")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("Redis 超时必须为正数")
        self.client = None
        if self.enabled:
            # 客户端按需连接。开启限流但 Redis 故障时，聊天入口会返回 503。
            # URL 可以含密码，不能写入日志、响应或配置对象的 repr。
            self.client = Redis.from_url(
                config.redis_url, socket_connect_timeout=self.timeout,
                socket_timeout=self.timeout, decode_responses=True,
                retry=Retry(NoBackoff(), 0),
            )

    async def check(self, owner):
        if not self.enabled:
            return
        key = f"qiwu:agent:rate:chat:user:{owner}"
        request_id = uuid.uuid4().hex
        try:
            # 总时限涵盖连接与命令执行。每次 HTTP 请求仅在入口调用一次。
            async with asyncio.timeout(self.timeout):
                allowed, retry_after = await self.client.eval(
                    SLIDING_WINDOW, 1, key, self.window_ms, self.limit, request_id,
                )
        except (RedisError, TimeoutError):
            # 不把 Redis 地址、密码或底层异常返回前端。已启用时按约定拒绝新请求。
            raise BusinessError("CHAT_RATE_LIMIT_UNAVAILABLE", "聊天限流服务暂不可用，请稍后重试。") from None
        if not allowed:
            raise BusinessError(
                "CHAT_RATE_LIMITED", f"请求较频繁，请约 {retry_after} 秒后再试。",
                retry_after=int(retry_after),
            )
        # 放行记录不退还。后续排队超时、断连或模型失败，都等它自然移出窗口。

    async def close(self):
        if self.client is not None:
            await self.client.aclose()
