package com.campusdash.gateway;

import org.junit.jupiter.api.Test;

import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;

class LocalTokenBucketTest {
    @Test
    void replenishesFractionallyAndStopsAtCapacity() {
        var nanos = new AtomicLong();
        var bucket = new LocalTokenBucket(2, 1, nanos::get);
        assertTrue(bucket.tryAcquire());
        nanos.set(250_000_000L);
        assertFalse(bucket.tryAcquire());
        nanos.set(500_000_000L);
        assertTrue(bucket.tryAcquire());
        nanos.set(10_000_000_000L);
        assertTrue(bucket.tryAcquire());
        assertFalse(bucket.tryAcquire());
    }

    @Test
    void simultaneousSubmissionsCannotSpendTheSameToken() {
        var bucket = new LocalTokenBucket(1000, 30, () -> 0L);
        assertEquals(30, IntStream.range(0, 1000).parallel().filter(i -> bucket.tryAcquire()).count());
    }
}
