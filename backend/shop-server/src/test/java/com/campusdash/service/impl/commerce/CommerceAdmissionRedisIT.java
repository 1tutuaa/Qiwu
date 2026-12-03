package com.campusdash.service.impl.commerce;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.util.UUID;

/** 真实 Redis 验证两个 API 适配器共享额度；只清理本用例的买家 key。 */
class CommerceAdmissionRedisIT {

    @Test
    void buyersHaveSeparateRollingWindowsAcrossServiceInstances() throws Exception {
        int port = Integer.parseInt(System.getenv().getOrDefault("SHOP_TEST_REDIS_PORT", "6380"));
        var connection = new LettuceConnectionFactory("127.0.0.1", port);
        connection.afterPropertiesSet();
        var redis = new StringRedisTemplate(connection);
        long buyer = Math.abs(UUID.randomUUID().getMostSignificantBits());
        String key = "shop:flash:rate:buyer:" + buyer;
        String other = "shop:flash:rate:buyer:" + (buyer + 1);
        try {
            var one = limiter(redis);
            var two = limiter(redis);
            assertTrue(one.checkBuyer(buyer).allowed()); // 首次调用预热连接和脚本。
            redis.delete(key);
            long accepted = java.util.stream.IntStream.range(0, 20).parallel()
                    .filter(i -> (i % 2 == 0 ? one : two).checkBuyer(buyer).allowed()).count();
            assertEquals(5, accepted);
            var denied = two.checkBuyer(buyer);
            assertFalse(denied.allowed());
            assertFalse(denied.unavailable());
            assertTrue(denied.retryMillis() > 0 && denied.retryMillis() <= 1000);
            assertTrue(two.checkBuyer(buyer + 1).allowed());
            // 模拟最早的一次放行已过窗口，余下四次仍然有效。
            var oldest = redis.opsForZSet().range(key, 0, 0).iterator().next();
            redis.opsForZSet().add(key, oldest, 0);
            assertTrue(one.checkBuyer(buyer).allowed());
            assertFalse(one.checkBuyer(buyer).allowed());
            assertTrue(redis.getExpire(key, java.util.concurrent.TimeUnit.MILLISECONDS) > 0);
            redis.delete(key);
            redis.opsForValue().set(key, "wrong-type");
            assertTrue(one.checkBuyer(buyer).unavailable());
        } finally {
            redis.delete(java.util.List.of(key, other));
            connection.destroy();
        }
    }
    private RedisCommerceAdmissionService limiter(StringRedisTemplate redis) {
        return com.campusdash.support.TestBeans.create(RedisCommerceAdmissionService.class,
                new String[]{"redis", "windowMillis", "limit"}, redis, 1000, 5);
    }
}
