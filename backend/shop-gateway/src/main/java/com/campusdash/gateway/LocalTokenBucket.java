package com.campusdash.gateway;

import java.util.function.LongSupplier;

/** 网关内的秒杀总桶。时钟使用单调纳秒，令牌只在请求到达时补算。 */
final class LocalTokenBucket {
    private final int tokensPerSecond;
    private final int capacity;
    private final LongSupplier clock;
    private long lastRefill;
    private double available;

    LocalTokenBucket(int tokensPerSecond, int capacity, LongSupplier clock) {
        if (tokensPerSecond < 1 || capacity < 1) {
            throw new IllegalArgumentException("秒杀补充速率和桶容量必须为正数");
        }
        this.tokensPerSecond = tokensPerSecond;
        this.capacity = capacity;
        this.clock = clock;
        this.lastRefill = clock.getAsLong();
        this.available = capacity;
    }

    /** 锁内只更新本地余额，请求转发和库存操作都在锁外。 */
    synchronized boolean tryAcquire() {
        long now = clock.getAsLong();
        double elapsedSeconds = (now - lastRefill) / 1_000_000_000.0;
        available = Math.min(capacity, available + elapsedSeconds * tokensPerSecond);
        lastRefill = now;
        if (available < 1) return false;
        available -= 1;
        return true;
    }
}
