package com.campusdash.service.commerce;

import com.campusdash.entity.commerce.Product;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.time.Duration;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ProductDetailCacheIT {
    private final String sku = "cache-" + UUID.randomUUID();
    private final String key = "shop:product:detail:" + sku.toUpperCase(java.util.Locale.ROOT);
    private final CatalogMapper catalog = mock(CatalogMapper.class);
    private final ObjectMapper json = new ObjectMapper();
    private LettuceConnectionFactory connection;
    private StringRedisTemplate redis;

    @BeforeEach
    void connect() {
        int port = Integer.parseInt(System.getenv().getOrDefault("SHOP_TEST_REDIS_PORT", "6380"));
        connection = new LettuceConnectionFactory("127.0.0.1", port);
        connection.afterPropertiesSet();
        redis = new StringRedisTemplate(connection);
    }

    @AfterEach
    void close() {
        redis.delete(key);
        connection.destroy();
    }

    @Test
    void missing_product_is_cached_briefly_and_becomes_visible_after_expiry() {
        var cache = new ProductDetailCache(catalog, connection, Runnable::run);
        when(catalog.find(sku)).thenReturn(Optional.empty());
        assertTrue(cache.find(sku).isEmpty());
        assertTrue(cache.find(sku).isEmpty());
        verify(catalog).find(sku);
        long ttl = redis.getExpire(key, TimeUnit.MILLISECONDS);
        assertTrue(ttl > 0 && ttl <= 15_000);

        var added = product(100);
        when(catalog.find(sku)).thenReturn(Optional.of(added));
        redis.delete(key); // 模拟短 TTL 到期后首次访问。
        assertEquals(added, cache.find(sku).orElseThrow());
        assertEquals(added, cache.find(sku).orElseThrow());
        verify(catalog, times(2)).find(sku);
    }

    @Test
    void reads_the_current_redis_snapshot_without_reloading_from_database() throws Exception {
        var cache = new ProductDetailCache(catalog, connection, Runnable::run);
        var original = product(100);
        var updated = product(150);
        when(catalog.find(sku)).thenReturn(Optional.of(original));
        assertEquals(original, cache.find(sku).orElseThrow());
        var entry = new ProductDetailCache.Entry(updated, System.currentTimeMillis() + 60_000);
        redis.opsForValue().set(key, json.writeValueAsString(entry), Duration.ofMinutes(5));
        assertEquals(updated, cache.find(sku).orElseThrow());
        verify(catalog).find(sku);
    }

    @Test
    void refresh_of_a_delisted_product_replaces_the_redis_snapshot() throws Exception {
        var old = product(100);
        long freshUntil = System.currentTimeMillis() + 60_000;
        redis.opsForValue().set(key, json.writeValueAsString(new ProductDetailCache.Entry(old, freshUntil)));
        var work = new ConcurrentLinkedQueue<Runnable>();
        var cache = new ProductDetailCache(catalog, connection, work::add);
        assertEquals(old, cache.find(sku).orElseThrow());
        assertTrue(work.isEmpty());

        // 模拟快照达到逻辑期限。
        redis.opsForValue().set(key, json.writeValueAsString(new ProductDetailCache.Entry(old, 1)));
        assertEquals(old, cache.find(sku).orElseThrow());
        assertEquals(1, work.size());
        when(catalog.find(sku)).thenReturn(Optional.empty());
        work.remove().run();
        assertTrue(cache.find(sku).isEmpty());
        verify(catalog).find(sku);
    }

    @Test
    void edit_during_refresh_cannot_leave_the_old_snapshot_in_redis() throws Exception {
        var old = product(100);
        var work = new ConcurrentLinkedQueue<Runnable>();
        var cache = new ProductDetailCache(catalog, connection, work::add);
        redis.opsForValue().set(key, json.writeValueAsString(new ProductDetailCache.Entry(old, 1)));
        // 在读取旧商品与回填 Redis 之间模拟管理事务刚刚提交。
        when(catalog.find(sku)).thenAnswer(call -> {
            cache.evictRedis(sku);
            return Optional.of(old);
        });
        assertEquals(old, cache.find(sku).orElseThrow());
        work.remove().run();
        assertFalse(redis.hasKey(key));
    }

    @Test
    void expired_detail_is_served_while_one_refresh_reloads_the_new_price() throws Exception {
        var old = product(100);
        var updated = product(150);
        redis.opsForValue().set(key, json.writeValueAsString(new ProductDetailCache.Entry(old, 1)), Duration.ofMinutes(5));
        when(catalog.find(sku)).thenReturn(Optional.of(updated));
        // 暂存后台任务，让所有请求都遇到同一份过期快照。
        var work = new ConcurrentLinkedQueue<Runnable>();
        var cache = new ProductDetailCache(catalog, connection, work::add);
        IntStream.range(0, 30).parallel().forEach(i -> assertEquals(old, cache.find(sku).orElseThrow()));
        verifyNoInteractions(catalog);
        assertEquals(1, work.size());
        long before = System.currentTimeMillis();
        work.remove().run();
        assertEquals(updated, cache.find(sku).orElseThrow());
        verify(catalog).find(sku);

        var entry = json.readValue(redis.opsForValue().get(key), ProductDetailCache.Entry.class);
        assertTrue(entry.freshUntil() >= before + 60_000 && entry.freshUntil() <= System.currentTimeMillis() + 90_000);
        long ttl = redis.getExpire(key, TimeUnit.SECONDS);
        assertTrue(ttl >= 299 && ttl <= 360);
    }

    private Product product(long price) {
        return new Product("P1", sku, "牛奶", "饮品", "250ml", "", price, 20, "", null, 0);
    }
}
