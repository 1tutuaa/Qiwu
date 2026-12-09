package com.campusdash.filter;

import jakarta.servlet.FilterChain;
import jakarta.servlet.http.HttpServletRequest;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

import java.io.IOException;
import java.util.Collections;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.*;

class EntryProtectionFilterTest {
    private final EntryProtectionFilter filter = new EntryProtectionFilter(1, 1, 1);
    private static final FilterChain OK = (req, res) -> {};
    private static final FilterChain BLOCKED = (req, res) -> fail("被拒请求不应进入业务层");

    private MockHttpServletResponse call(String method, String path, FilterChain chain) throws Exception {
        var response = new MockHttpServletResponse();
        filter.doFilter(new MockHttpServletRequest(method, path), response, chain);
        return response;
    }

    @Test
    void flashSubmissionsShareOneBucketAcrossActivities() throws Exception {
        assertEquals(200, call("POST", "/api/shop/flash-sales/1/requests", OK).getStatus());
        var denied = call("POST", "/api/shop/flash-sales/2/requests/", BLOCKED);
        assertEquals(429, denied.getStatus());
        assertTrue(denied.getContentAsString().contains("RATE_LIMITED"));
        assertEquals("1", denied.getHeader("Retry-After"));
        assertEquals(200, call("POST", "/api/shop/orders", OK).getStatus());
        assertEquals(200, call("GET", "/api/shop/flash-sales/requests/2", OK).getStatus());
    }

    @Test
    void recoveryReadsHaveTwentyIndependentSlots() throws Exception {
        var entered = new CountDownLatch(20);
        var release = new CountDownLatch(1);
        try (var threads = Executors.newVirtualThreadPerTaskExecutor()) {
            var reads = new java.util.ArrayList<java.util.concurrent.Future<Integer>>();
            try {
                for (int i = 0; i < 20; i++) {
                    reads.add(threads.submit(() -> call("GET", "/api/shop/orders/42", (req, res) -> {
                        entered.countDown();
                        try {
                            if (!release.await(5, TimeUnit.SECONDS)) throw new IOException("timeout");
                        } catch (InterruptedException ex) { throw new IOException(ex); }
                    }).getStatus()));
                }
                assertTrue(entered.await(5, TimeUnit.SECONDS));
                var denied = call("GET", "/api/shop/me", BLOCKED);
                assertEquals(503, denied.getStatus());
                assertEquals("1", denied.getHeader("Retry-After"));
                assertEquals(200, call("POST", "/api/shop/orders", OK).getStatus());
            } finally { release.countDown(); }
            for (var read : reads) assertEquals(200, read.get());
        }
        assertEquals(200, call("GET", "/api/shop/me", OK).getStatus());
    }

    @Test
    void ordinarySlotIsReleasedAfterBusinessFailure() throws Exception {
        assertThrows(IOException.class, () -> call("GET", "/api/health", (req, res) -> {
            throw new IOException("模拟下游失败");
        }));
        assertEquals(200, call("GET", "/api/health", OK).getStatus());
    }

    @Test
    void asyncRequestHoldsSlotUntilCompletion() throws Exception {
        var request = new MockHttpServletRequest("GET", "/api/health");
        request.setAsyncSupported(true);
        var response = new MockHttpServletResponse();
        filter.doFilter(request, response, (req, res) -> req.startAsync(req, res));
        assertEquals(503, call("GET", "/api/health", BLOCKED).getStatus());
        request.getAsyncContext().complete();
        assertEquals(200, call("GET", "/api/health", OK).getStatus());
    }

    @Test
    void upgradedSocketHoldsOrdinarySlotUntilClose() throws Exception {
        var request = new MockHttpServletRequest("GET", "/ws");
        request.addHeader("Upgrade", "websocket");
        var response = new MockHttpServletResponse();
        filter.doFilter(request, response, (req, res) -> response.setStatus(101));
        assertEquals(503, call("GET", "/api/health", BLOCKED).getStatus());
        assertEquals(200, call("GET", "/api/shop/me", OK).getStatus());
        ((Runnable) request.getAttribute(EntryProtectionFilter.WS_PERMIT)).run();
        assertEquals(200, call("GET", "/api/health", OK).getStatus());
    }

    @Test
    void internalPathAndUntrustedHeadersStayPrivate() throws Exception {
        assertEquals(404, call("GET", "/api/internal/stats", BLOCKED).getStatus());
        var request = new MockHttpServletRequest("GET", "/api/health");
        request.addHeader("X-User-Id", "123");
        request.addHeader("Authorization", "test");
        filter.doFilter(request, new MockHttpServletResponse(), (req, res) -> {
            var http = (HttpServletRequest) req;
            assertNull(http.getHeader("x-user-id"));
            assertFalse(http.getHeaders("X-User-Id").hasMoreElements());
            assertFalse(Collections.list(http.getHeaderNames()).contains("X-User-Id"));
            assertEquals("test", http.getHeader("Authorization"));
        });
    }
}
