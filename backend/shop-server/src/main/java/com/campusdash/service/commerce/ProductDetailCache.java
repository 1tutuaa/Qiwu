package com.campusdash.service.commerce;

import com.campusdash.entity.commerce.Product;
import com.campusdash.mapper.commerce.CatalogMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.dao.DataAccessException;
import org.springframework.data.redis.connection.RedisConnectionFactory;
import org.springframework.data.redis.core.RedisTemplate;
import org.springframework.data.redis.serializer.Jackson2JsonRedisSerializer;
import org.springframework.data.redis.serializer.RedisSerializer;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.concurrent.ThreadLocalRandom;

/** 展示用商品快照。报价、下单仍按数据库里的价格与库存处理。 */
@Service
public class ProductDetailCache {
    private static final Logger log = LoggerFactory.getLogger(ProductDetailCache.class);
    private static final Duration EMPTY_TTL = Duration.ofSeconds(15);

    // freshUntil 是逻辑到期时间（毫秒）；product 为 null 表示查过数据库，商品不存在或已下架。
    record Entry(Product product, long freshUntil) {
        boolean fresh() {
            return product == null || System.currentTimeMillis() < freshUntil;
        }
    }

    private final CatalogMapper catalog;
    private final RedisTemplate<String, Entry> redis;
    private final Executor executor;
    private final Map<String, CompletableFuture<Entry>> refreshing = new HashMap<>();

    public ProductDetailCache(CatalogMapper catalog, RedisConnectionFactory connection,
                              @Qualifier("applicationTaskExecutor") Executor executor) {
        this.catalog = catalog;
        this.executor = executor;
        this.redis = new RedisTemplate<>();
        redis.setConnectionFactory(connection);
        redis.setKeySerializer(RedisSerializer.string());
        redis.setValueSerializer(new Jackson2JsonRedisSerializer<>(Entry.class));
        redis.afterPropertiesSet();
    }

    public Optional<Product> find(String skuId) {
        String key = redisKey(skuId);
        Entry cached;
        try {
            cached = redis.opsForValue().get(key);
        } catch (DataAccessException unavailable) {
            return catalog.find(skuId);
        }
        if (cached == null) {
            // 首次访问或 key 已物理过期，手上没有旧值，等待本次加载。
            cached = refresh(skuId, key).join();
        } else if (!cached.fresh()) {
            // 逻辑过期时只触发后台刷新，这次请求立即拿旧详情。
            refresh(skuId, key);
        }
        return Optional.ofNullable(cached.product());
    }

    // 短暂同步只用于登记任务。查库在工作线程上进行，同一 SKU 的并发请求复用一个任务。
    private synchronized CompletableFuture<Entry> refresh(String skuId, String key) {
        var running = refreshing.get(key);
        if (running != null) return running;
        var task = CompletableFuture.supplyAsync(() -> reload(skuId, key), executor);
        refreshing.put(key, task);
        task.whenComplete((entry, error) -> {
            synchronized (this) {
                refreshing.remove(key, task);
            }
            if (error != null) log.warn("商品详情刷新失败 skuId={}", skuId, error);
        });
        return task;
    }

    private Entry reload(String skuId, String key) {
        // 排队期间另一个任务可能已写入新值，回查前再读一次。
        Entry current;
        try {
            current = redis.opsForValue().get(key);
        } catch (DataAccessException unavailable) {
            return new Entry(catalog.find(skuId).orElse(null), 0);
        }
        if (current != null && current.fresh()) {
            return current;
        }

        Product product = catalog.find(skuId).orElse(null);
        var random = ThreadLocalRandom.current();
        long freshUntil = product == null ? 0
                : System.currentTimeMillis() + Duration.ofSeconds(random.nextInt(60, 91)).toMillis();
        var entry = new Entry(product, freshUntil);
        // 正常快照多留几分钟供过期时读取，各 SKU 的刷新和实际删除时间分别打散。
        Duration ttl = product == null ? EMPTY_TTL : Duration.ofSeconds(random.nextInt(300, 361));
        try {
            redis.opsForValue().set(key, entry, ttl);
        } catch (DataAccessException unavailable) {
            log.debug("数据库已返回商品详情，Redis 回填失败 skuId={}", skuId, unavailable);
        }
        return entry;
    }

    private String redisKey(String skuId) {
        // MySQL 的 SKU 查询忽略大小写，所有写法应命中同一个 Redis key。
        return "shop:product:detail:" + skuId.toUpperCase(Locale.ROOT);
    }

    public void evictRedis(String skuId) {
        String key = redisKey(skuId);
        CompletableFuture<Entry> running;
        synchronized (this) {
            running = refreshing.get(key);
        }
        deleteRedisKey(key);
        // 若本机已有刷新读到了修改前的数据库快照，它可能稍后写回旧值。
        if (running != null) running.whenComplete((entry, error) -> deleteRedisKey(key));
    }

    private void deleteRedisKey(String key) {
        try {
            redis.delete(key);
        } catch (DataAccessException unavailable) {
            log.warn("SKU 已提交修改，Redis 删除失败，等待详情过期 key={}", key, unavailable);
        }
    }
}
