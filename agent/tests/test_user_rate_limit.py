"""用户级入口契约测试。Lua 的并发与窗口边界另由真实 Redis 验证脚本覆盖。"""
from collections import Counter
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from redis.exceptions import ConnectionError as RedisConnectionError

from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.governance.rate_limit import UserRateLimiter
from test_commerce import make_client, FakeModel, QUOTE


AUTH = {"Authorization": "Bearer a"}


class CountingLimiter:
    """入口测试只观察谁被计数；窗口算法由真正的 Lua 脚本验证。"""
    def __init__(self, limit=2):
        self.counts = Counter()
        self.limit = limit

    async def check(self, owner):
        if self.counts[owner] >= self.limit:
            raise BusinessError("CHAT_RATE_LIMITED", "请求较频繁，请约 17 秒后再试。", retry_after=17)
        self.counts[owner] += 1

    async def close(self):
        pass


def test_all_chat_routes_share_user_quota_and_return_http_429(tmp_path):
    client, store, _ = make_client(tmp_path, FakeModel([AIMessage(content="收到"), AIMessage(content="另一个用户")]))
    limiter = CountingLimiter()
    client.app.state.runtime.rate_limiter = limiter
    body = {"session_id": "rate-first", "message": "你好"}
    assert client.post("/shop-agent/chat", json=body, headers=AUTH).status_code == 200
    # 即使没有待恢复节点，恢复请求也经过入口并占一次额度。
    assert client.post("/shop-agent/sessions/rate-first/resume/stream", json={}, headers=AUTH).status_code == 200
    assert limiter.counts["1001"] == 2
    requests = [
        ("/chat", {"session_id": "rate-second", "message": "你好"}),
        ("/chat/stream", {"session_id": "rate-third", "message": "你好"}),
        ("/sessions/rate-first/resume", {}),
        ("/sessions/rate-first/resume/stream", {}),
    ]
    for path, data in requests:
        response = client.post("/shop-agent" + path, json=data, headers=AUTH)
        assert response.status_code == 429
        assert response.headers["Retry-After"] == "17"
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["retry_after"] == 17
        assert response.json()["code"] == "CHAT_RATE_LIMITED"
    assert limiter.counts["1001"] == 2
    assert client.post("/shop-agent/chat", json={"session_id": "other-user", "message": "你好"},
                       headers={"Authorization": "Bearer b"}).status_code == 200
    assert limiter.counts["2001"] == 1
    # 历史与用户确认走自己的业务入口，额度耗尽时仍可读取和确认。
    assert client.get("/shop-agent/sessions/rate-first", headers=AUTH).status_code == 200
    assert client.get("/shop-agent/sessions", headers=AUTH).status_code == 200
    action = store.prepare("1001", "rate-first", "order", QUOTE)
    assert client.post(f"/shop-agent/actions/{action['id']}/decision", json={"approved": True}, headers=AUTH).status_code == 200
    assert limiter.counts["1001"] == 2


@pytest.mark.parametrize("stream", [False, True])
def test_authentication_and_ownership_precede_rate_check(tmp_path, stream):
    client, store, _ = make_client(tmp_path)
    limiter = CountingLimiter()
    client.app.state.runtime.rate_limiter = limiter
    store.session("owned-chat", "2001")
    path = "/shop-agent/chat/stream" if stream else "/shop-agent/chat"
    body = {"session_id": "owned-chat", "message": "你好"}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers=AUTH).status_code == 403
    assert not limiter.counts


@pytest.mark.parametrize("stream", [False, True])
def test_redis_failure_returns_503_before_model_and_stream(tmp_path, stream):
    model = FakeModel()
    client, _, _ = make_client(tmp_path, model)
    limiter = UserRateLimiter(Config(chat_rate_limit_enabled=True))
    # 客户端还未建立连接，替换成失败响应来验证错误的完整传递和脱敏。
    limiter.client = AsyncMock()
    limiter.client.eval.side_effect = RedisConnectionError("redis://private:password@internal:6379")
    client.app.state.runtime.rate_limiter = limiter
    path = "/shop-agent/chat/stream" if stream else "/shop-agent/chat"
    response = client.post(path, json={"session_id": "redis-down", "message": "你好"}, headers=AUTH)
    assert response.status_code == 503
    assert response.json()["code"] == "CHAT_RATE_LIMIT_UNAVAILABLE"
    assert "password" not in response.text and "internal" not in response.text
    assert response.headers["content-type"].startswith("application/json")
    assert len(model.answers) == 1


def test_admitted_request_keeps_quota_when_queue_is_busy(tmp_path):
    client, _, _ = make_client(tmp_path)
    limiter = CountingLimiter(limit=1)
    client.app.state.runtime.rate_limiter = limiter
    client.app.state.runtime.admission.waiting = client.app.state.runtime.config.queue_limit
    body = {"session_id": "busy-test", "message": "你好"}
    first = client.post("/shop-agent/chat", json=body, headers=AUTH)
    assert first.json()["code"] == "AGENT_BUSY"
    second = client.post("/shop-agent/chat", json=body, headers=AUTH)
    assert second.json()["code"] == "CHAT_RATE_LIMITED"
    assert limiter.counts["1001"] == 1


@pytest.mark.asyncio
async def test_disabled_limiter_does_not_create_connection():
    limiter = UserRateLimiter(Config())
    await limiter.check("1001")
    assert limiter.client is None
    await limiter.close()


@pytest.mark.parametrize("changes", [
    {"chat_rate_limit": 0}, {"chat_rate_window_seconds": 0},
    {"redis_timeout": 0}, {"redis_timeout": float("nan")},
])
def test_invalid_limits_are_rejected(changes):
    with pytest.raises(ValueError):
        UserRateLimiter(Config(**changes))
