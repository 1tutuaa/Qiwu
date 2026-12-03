package com.campusdash.gateway;

import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpServer;

import org.junit.jupiter.api.*;
import org.springframework.boot.test.autoconfigure.web.reactive.AutoConfigureWebTestClient;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.reactive.server.WebTestClient;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/** 实际启动 WebFlux 网关，通过随机端口访问临时后端，验证路由与过滤顺序。 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@AutoConfigureWebTestClient
class GatewayHttpIT {
    static final HttpServer backend;
    static final AtomicInteger forwarded = new AtomicInteger();
    static final AtomicReference<String> identityHeader = new AtomicReference<>();

    static {
        try {
            backend = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            backend.createContext(
                    "/",
                    exchange -> {
                        forwarded.incrementAndGet();
                        identityHeader.set(exchange.getRequestHeaders().getFirst("X-User-Id"));
                        byte[] body =
                                "{\"code\":\"OK\",\"data\":null}".getBytes(StandardCharsets.UTF_8);
                        exchange.getResponseHeaders().set("Content-Type", "application/json");
                        exchange.getResponseHeaders()
                                .set("Access-Control-Allow-Origin", "http://localhost:5173");
                        exchange.getResponseHeaders()
                                .set("Access-Control-Allow-Credentials", "true");
                        exchange.sendResponseHeaders(200, body.length);
                        exchange.getResponseBody().write(body);
                        exchange.close();
                    });
            backend.start();
        } catch (Exception failure) {
            throw new ExceptionInInitializerError(failure);
        }
    }

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("dash.gateway.flash-capacity", () -> "1");
        registry.add("dash.gateway.flash-rate", () -> "1");
        registry.add(
                "dash.gateway.backend-uri",
                () -> "http://127.0.0.1:" + backend.getAddress().getPort());
    }

    @org.springframework.boot.test.web.server.LocalServerPort int port;
    WebTestClient client;

    @BeforeEach
    void connectHttp() {
        client = WebTestClient.bindToServer().baseUrl("http://127.0.0.1:" + port).build();
    }

    @AfterAll
    static void close() {
        backend.stop(0);
    }

    @Test
    void routeRemovesSpoofedIdentityAndDeduplicatesCorsResponse() {
        client.get()
                .uri("/api/health")
                .header("Origin", "http://localhost:5173")
                .header("X-User-Id", "9001")
                .exchange()
                .expectStatus()
                .isOk()
                .expectHeader()
                .valueEquals("Access-Control-Allow-Origin", "http://localhost:5173")
                .expectBody()
                .jsonPath("$.code")
                .isEqualTo("OK");
        assertNull(identityHeader.get());
    }

    @Test
    void flashBurstIsRejectedBeforeBackendAndOtherRoutesStayAvailable() {
        int before = forwarded.get();
        int denied = 0;
        for (int i = 0; i < 10; i++) {
            var response = client.post().uri("/api/shop/flash-sales/" + i + "/requests")
                    .exchange().expectBody().returnResult();
            if (response.getStatus().value() == 429) {
                denied++;
                assertEquals("1", response.getResponseHeaders().getFirst("Retry-After"));
            } else {
                assertEquals(200, response.getStatus().value());
            }
        }
        assertTrue(denied > 0);
        assertEquals(10 - denied, forwarded.get() - before);
        client.post().uri("/api/shop/orders").exchange().expectStatus().isOk();
        client.get().uri("/api/shop/flash-sales/requests/42").exchange().expectStatus().isOk();
    }

    @Test
    void internalEndpointNeverReachesBackend() {
        int previous = forwarded.get();
        client.get().uri("/api/internal/cache-stats").exchange().expectStatus().isNotFound();
        assertEquals(previous, forwarded.get());
    }

    @Test
    void corsPreflightAllowsRequestIdAndExposesRetryAfter() {
        client.options()
                .uri("/api/shop/orders/1/pay")
                .header("Origin", "http://localhost:5173")
                .header("Access-Control-Request-Method", "POST")
                .header("Access-Control-Request-Headers", "Authorization,Content-Type,X-Request-Id")
                .exchange()
                .expectStatus()
                .isOk()
                .expectHeader()
                .valueEquals("Access-Control-Expose-Headers", "Retry-After, X-Renewed-Token");
    }

    @Test
    void shopOriginAndIdempotencyKeyAreAllowedButForeignOriginIsRejected() {
        client.options()
                .uri("/api/shop/orders")
                .header("Origin", "http://127.0.0.1:5174")
                .header("Access-Control-Request-Method", "POST")
                .header(
                        "Access-Control-Request-Headers",
                        "Authorization,Content-Type,Idempotency-Key")
                .exchange()
                .expectStatus()
                .isOk()
                .expectHeader()
                .valueEquals("Access-Control-Allow-Origin", "http://127.0.0.1:5174");
        client.options()
                .uri("/api/shop/orders")
                .header("Origin", "https://untrusted.example")
                .header("Access-Control-Request-Method", "POST")
                .exchange()
                .expectStatus()
                .isForbidden();
    }
}
