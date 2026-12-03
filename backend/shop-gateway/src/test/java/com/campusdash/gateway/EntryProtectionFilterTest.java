package com.campusdash.gateway;

import static org.junit.jupiter.api.Assertions.*;

import com.campusdash.support.TestBeans;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.mock.http.server.reactive.MockServerHttpRequest;
import org.springframework.mock.web.server.MockServerWebExchange;

import reactor.core.publisher.Mono;

import java.net.InetSocketAddress;
import java.util.concurrent.atomic.AtomicBoolean;

class EntryProtectionFilterTest {

    private EntryProtectionFilter filter() {
        return TestBeans.create(EntryProtectionFilter.class,
                new String[]{"maxConcurrent", "flashRate", "flashCapacity"}, 10, 1, 1);
    }

    @Test
    void onlyFlashSubmissionsShareTheSameBucket() {
        var filter = filter();
        TestBeans.setField(filter, "flashBucket", new LocalTokenBucket(1, 1, () -> 0L));
        var accepted = new AtomicBoolean();
        var first = MockServerWebExchange.from(MockServerHttpRequest.post("/api/shop/flash-sales/42/requests"));
        filter.filter(first, e -> { accepted.set(true); return Mono.empty(); }).block();
        assertTrue(accepted.get());
        var next = MockServerWebExchange.from(MockServerHttpRequest.post("/api/shop/flash-sales/43/requests"));
        filter.filter(next, e -> Mono.error(new AssertionError("超额应留在网关"))).block();
        assertEquals(HttpStatus.TOO_MANY_REQUESTS, next.getResponse().getStatusCode());
        assertEquals("1", next.getResponse().getHeaders().getFirst("Retry-After"));
        for (var req : java.util.List.of(MockServerHttpRequest.post("/api/shop/orders"),
                MockServerHttpRequest.post("/api/shop/quotes"), MockServerHttpRequest.post("/api/auth/login"),
                MockServerHttpRequest.post("/api/shop/flash-sales/42/publish"),
                MockServerHttpRequest.get("/api/shop/flash-sales/requests/123"))) {
            accepted.set(false);
            filter.filter(MockServerWebExchange.from(req), e -> { accepted.set(true); return Mono.empty(); }).block();
            assertTrue(accepted.get());
        }
    }

    @Test
    void forgedForwardedIdentityIsIgnoredAndHeadersAreRemoved() {
        var exchange =
                MockServerWebExchange.from(
                        MockServerHttpRequest.post("/api/shop/orders/1/pay")
                                .remoteAddress(new InetSocketAddress("203.0.113.7", 42))
                                .header("X-Forwarded-For", "1.2.3.4")
                                .header("X-User-Id", "9001"));
        var filter = filter();
        AtomicBoolean forwarded = new AtomicBoolean();
        filter.filter(
                        exchange,
                        e -> {
                            assertNull(e.getRequest().getHeaders().getFirst("X-User-Id"));
                            assertNull(e.getRequest().getHeaders().getFirst("X-Forwarded-For"));
                            forwarded.set(true);
                            return Mono.empty();
                        })
                .block();
        assertTrue(forwarded.get());
    }

    @Test
    void internalEndpointAndEncodedBypassesNeverReachBackend() {
        for (String path :
                new String[] {
                    "/api/internal/stats",
                    "/api//internal/stats",
                    "/api/%69nternal/stats",
                    "/api/internal;xx/stats"
                }) {
            var exchange = MockServerWebExchange.from(MockServerHttpRequest.get(path));
            filter()
                    .filter(
                            exchange,
                            e -> {
                                fail("不得转发内部路径");
                                return Mono.empty();
                            })
                    .block();
            assertTrue(exchange.getResponse().getStatusCode().is4xxClientError());
        }
    }

}
