package com.campusdash.gateway;

import jakarta.annotation.PostConstruct;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;

import reactor.core.publisher.Mono;

import java.nio.charset.StandardCharsets;
import java.util.concurrent.Semaphore;
import java.util.regex.Pattern;

/** 网关并发保护、秒杀总量控制，以及代理请求头清理。 */
@Component
public class EntryProtectionFilter implements WebFilter, Ordered {

    private static final Pattern FLASH_SUBMIT = Pattern.compile("/api/shop/flash-sales/[^/]+/requests/?");
    private final Semaphore recoveryConcurrency = new Semaphore(20);
    private Semaphore concurrency;
    private LocalTokenBucket flashBucket;

    @Value("${dash.gateway.max-concurrent:1000}")
    private int maxConcurrent;
    @Value("${dash.gateway.flash-rate:1000}")
    private int flashRate;
    @Value("${dash.gateway.flash-capacity:3000}")
    private int flashCapacity;

    @PostConstruct
    private void initializeDependencies() {
        if (maxConcurrent < 1) throw new IllegalArgumentException("网关并发名额必须为正数");
        concurrency = new Semaphore(maxConcurrent);
        // 过滤器是单例。不同用户和活动的秒杀提交都从这一个桶取令牌。
        flashBucket = new LocalTokenBucket(flashRate, flashCapacity, System::nanoTime);
    }

    @Override
    public int getOrder() {
        return Ordered.HIGHEST_PRECEDENCE + 10;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        String raw = exchange.getRequest().getURI().getRawPath().toLowerCase(java.util.Locale.ROOT);
        if (raw.contains("%") || raw.contains(";") || raw.contains("\\") || raw.contains(".."))
            return reject(exchange, HttpStatus.BAD_REQUEST, "INVALID_PATH", "请求路径无效", 0);
        String path = exchange.getRequest().getURI().normalize().getRawPath().replaceAll("/+", "/");
        if (path.equals("/api/internal") || path.startsWith("/api/internal/"))
            return reject(exchange, HttpStatus.NOT_FOUND, "NOT_FOUND", "路径不存在", 0);
        String method = exchange.getRequest().getMethod().name();
        boolean recovery = method.equals("GET") && (path.equals("/api/shop/me")
                || path.equals("/api/shop/orders") || path.startsWith("/api/shop/orders/")
                || path.startsWith("/api/shop/order-requests/"));
        Semaphore permits = recovery ? recoveryConcurrency : concurrency;
        if (method.equals("POST") && FLASH_SUBMIT.matcher(path).matches() && !flashBucket.tryAcquire()) {
            return reject(exchange, HttpStatus.TOO_MANY_REQUESTS, "RATE_LIMITED", "抢购人数较多，请稍后再试", 1000);
        }
        if (!permits.tryAcquire()) {
            return reject(exchange, HttpStatus.SERVICE_UNAVAILABLE, "GATEWAY_BUSY", "网关繁忙，请稍后再试", 1000);
        }
        ServerWebExchange sanitized =
                exchange.mutate()
                        .request(
                                request ->
                                        request.headers(
                                                headers -> {
                                                    headers.remove("X-User-Id");
                                                    headers.remove("X-Internal-Token");
                                                    headers.remove("Forwarded");
                                                    headers.remove("X-Forwarded-For");
                                                    headers.remove("X-Forwarded-Host");
                                                    headers.remove("X-Forwarded-Proto");
                                                    headers.remove("X-Forwarded-Port");
                                                    headers.remove("X-Forwarded-Prefix");
                                                    headers.remove("X-Real-IP");
                                                }))
                        .build();
        return Mono.defer(() -> chain.filter(sanitized)).doFinally(signal -> permits.release());
    }

    private Mono<Void> reject(
            ServerWebExchange exchange, HttpStatus status, String code, String message, long retryMillis) {
        var response = exchange.getResponse();
        response.setStatusCode(status);
        response.getHeaders().setContentType(MediaType.APPLICATION_JSON);
        response.getHeaders().set("Access-Control-Expose-Headers", "Retry-After");
        if (retryMillis > 0)
            response.getHeaders()
                    .set("Retry-After", String.valueOf(Math.max(1, (retryMillis + 999) / 1000)));
        byte[] body =
                ("{\"code\":\"" + code + "\",\"message\":\"" + message + "\",\"data\":null}")
                        .getBytes(StandardCharsets.UTF_8);
        return response.writeWith(Mono.just(response.bufferFactory().wrap(body)));
    }
}
