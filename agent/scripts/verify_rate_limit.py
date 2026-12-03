"""连接真实 Redis 验证滑动窗口。仅创建和清理本次随机测试用户的 key。"""
import argparse
import asyncio
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path

from redis.asyncio import Redis

from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.governance.rate_limit import UserRateLimiter, SLIDING_WINDOW


async def verify(report):
    config = replace(Config.load(), chat_rate_limit_enabled=True, chat_rate_window_seconds=10,
                     chat_rate_limit=10, redis_timeout=2)
    config.redis_url = os.environ.get("SHOP_TEST_REDIS_URL", config.redis_url)
    connection = Redis.from_url(config.redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)
    limiters = [UserRateLimiter(config) for _ in range(3)]
    owner = "rate-verify-" + uuid.uuid4().hex
    other = owner + "-other"
    boundary = owner + "-boundary"
    keys = [f"qiwu:agent:rate:chat:user:{user}" for user in (owner, other, boundary)]
    try:
        report["redis_version"] = (await connection.info("server"))["redis_version"]

        async def attempt(number):
            try:
                await limiters[number % len(limiters)].check(owner)
                return "allowed"
            except BusinessError as error:
                return error.code

        results = await asyncio.gather(*(attempt(number) for number in range(50)))
        report["concurrency"] = {"clients": 3, "requests": 50, "allowed": results.count("allowed"),
                                 "denied": results.count("CHAT_RATE_LIMITED"), "stored": await connection.zcard(keys[0])}
        assert report["concurrency"] == {"clients": 3, "requests": 50, "allowed": 10, "denied": 40, "stored": 10}
        before = await connection.pttl(keys[0])
        assert await attempt(0) == "CHAT_RATE_LIMITED"
        after = await connection.pttl(keys[0])
        assert 0 < after <= before
        report["denial_does_not_extend_ttl"] = True

        await limiters[0].check(other)
        assert await connection.zcard(keys[1]) == 1
        report["user_isolation"] = True
        # 重放已经登记的请求 ID。重放不会再占额度，也不会把原时间向后移动。
        member, score = (await connection.zrange(keys[0], 0, 0, withscores=True))[0]
        replay = await connection.eval(SLIDING_WINDOW, 1, keys[0], 10000, 10, member)
        assert replay == [1, 0] and await connection.zscore(keys[0], member) == score
        assert await connection.zcard(keys[0]) == 10
        report["script_replay_keeps_original_record"] = True

        short = UserRateLimiter(replace(config, chat_rate_window_seconds=1, chat_rate_limit=2))
        limiters.append(short)
        # 用 Redis 的时间构造窗口内外记录，避免依赖本机时钟。
        await connection.eval("""
            local clock = redis.call('TIME')
            local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
            redis.call('ZADD', KEYS[1], now-1100, 'expired', now-800, 'early', now-200, 'recent')
            redis.call('PEXPIRE', KEYS[1], 1000)
            return 1
        """, 1, keys[2])
        try:
            await short.check(boundary)
        except BusinessError as error:
            assert error.code == "CHAT_RATE_LIMITED" and error.retry_after == 1
        else:
            raise AssertionError("两条窗口内记录应拒绝新请求")
        assert await connection.zscore(keys[2], "expired") is None
        await asyncio.sleep(.3)
        await short.check(boundary)
        assert await connection.zscore(keys[2], "early") is None
        assert await connection.zscore(keys[2], "recent") is not None
        assert await connection.zcard(keys[2]) == 2
        report["sliding_expiry"] = True
        await asyncio.sleep(1.1)
        assert not await connection.exists(keys[2])
        await short.check(boundary)
        assert await connection.zcard(keys[2]) == 1
        report["idle_key_expires_and_recovers"] = True
        report["passed"] = True
    finally:
        try:
            await connection.delete(*keys)
        finally:
            await connection.aclose()
            for limiter in limiters:
                await limiter.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    path = Path(args.output)
    if path.exists():
        raise SystemExit("报告已存在，请使用新的文件名。")
    report = {"passed": False}
    try:
        asyncio.run(verify(report))
    except Exception as error:
        report["error"] = type(error).__name__
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
