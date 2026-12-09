package com.campusdash.filter;

import jakarta.servlet.AsyncEvent;
import jakarta.servlet.AsyncListener;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.util.Collections;
import java.util.Enumeration;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Pattern;

/** 在 MVC 鉴权和买家限流之前执行进程级入口限流。 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class EntryProtectionFilter extends OncePerRequestFilter {
    public static final String WS_PERMIT = EntryProtectionFilter.class.getName() + ".wsPermit";
    private static final Pattern FLASH_SUBMIT = Pattern.compile("/api/shop/flash-sales/[^/]+/requests/?");
    private static final Set<String> UNTRUSTED = Set.of("x-user-id", "x-internal-token", "forwarded",
            "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port",
            "x-forwarded-prefix", "x-real-ip");
    private final Semaphore ordinary;
    private final Semaphore recovery = new Semaphore(20);
    private final LocalTokenBucket flash;

    public EntryProtectionFilter(@Value("${dash.entry.max-concurrent:1000}") int maxConcurrent,
                                 @Value("${dash.entry.flash-rate:1000}") int flashRate,
                                 @Value("${dash.entry.flash-capacity:3000}") int flashCapacity) {
        if (maxConcurrent < 1) throw new IllegalArgumentException("并发名额必须为正数");
        ordinary = new Semaphore(maxConcurrent);
        flash = new LocalTokenBucket(flashRate, flashCapacity, System::nanoTime);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        String raw = request.getRequestURI().substring(request.getContextPath().length());
        if (raw.contains("%") || raw.contains(";") || raw.contains("\\") || raw.contains("..")) {
            reject(response, 400, "INVALID_PATH", "请求路径无效");
            return;
        }
        String path = raw.replaceAll("/+", "/");
        if (path.equals("/api/internal") || path.startsWith("/api/internal/")) {
            reject(response, 404, "NOT_FOUND", "路径不存在");
            return;
        }
        if ("POST".equals(request.getMethod()) && FLASH_SUBMIT.matcher(path).matches() && !flash.tryAcquire()) {
            reject(response, 429, "RATE_LIMITED", "抢购人数较多，请稍后再试");
            return;
        }
        boolean isRecovery = "GET".equals(request.getMethod()) && (path.equals("/api/shop/me")
                || path.equals("/api/shop/orders") || path.startsWith("/api/shop/orders/")
                || path.startsWith("/api/shop/order-requests/"));
        Semaphore permits = isRecovery ? recovery : ordinary;
        if (!permits.tryAcquire()) {
            reject(response, 503, "GATEWAY_BUSY", "网关繁忙，请稍后再试");
            return;
        }
        boolean websocket = "websocket".equalsIgnoreCase(request.getHeader("Upgrade"));
        AtomicBoolean released = new AtomicBoolean();
        Runnable release = () -> {
            if (released.compareAndSet(false, true)) permits.release();
        };
        if (websocket) request.setAttribute(WS_PERMIT, release);
        try {
            chain.doFilter(new SanitizedRequest(request), response);
        } finally {
            // 成功升级的连接由 WsHandler 在会话关闭时归还名额。
            if (request.isAsyncStarted()) {
                try {
                    request.getAsyncContext().addListener(new CompletionListener(release));
                } catch (IllegalStateException alreadyCompleted) {
                    release.run();
                }
            } else if (!websocket || response.getStatus() != 101) {
                release.run();
            }
        }
    }

    private record CompletionListener(Runnable release) implements AsyncListener {
        @Override public void onComplete(AsyncEvent event) { release.run(); }
        @Override public void onStartAsync(AsyncEvent event) { event.getAsyncContext().addListener(this); }
        @Override public void onTimeout(AsyncEvent event) { /* 最终由 onComplete 归还。 */ }
        @Override public void onError(AsyncEvent event) { /* 错误分派仍属于同一请求。 */ }
    }

    private static void reject(HttpServletResponse response, int status, String code, String message)
            throws IOException {
        response.setStatus(status);
        response.setContentType("application/json;charset=UTF-8");
        if (status == 429 || status == 503) response.setHeader("Retry-After", "1");
        response.getWriter().write("{\"code\":\"" + code + "\",\"message\":\"" + message + "\",\"data\":null}");
    }

    private static class SanitizedRequest extends HttpServletRequestWrapper {
        SanitizedRequest(HttpServletRequest request) { super(request); }

        @Override public String getHeader(String name) {
            return UNTRUSTED.contains(name.toLowerCase(Locale.ROOT)) ? null : super.getHeader(name);
        }
        @Override public long getDateHeader(String name) {
            return UNTRUSTED.contains(name.toLowerCase(Locale.ROOT)) ? -1 : super.getDateHeader(name);
        }
        @Override public int getIntHeader(String name) {
            return UNTRUSTED.contains(name.toLowerCase(Locale.ROOT)) ? -1 : super.getIntHeader(name);
        }
        @Override public Enumeration<String> getHeaders(String name) {
            return UNTRUSTED.contains(name.toLowerCase(Locale.ROOT)) ? Collections.emptyEnumeration() : super.getHeaders(name);
        }
        @Override public Enumeration<String> getHeaderNames() {
            var names = Collections.list(super.getHeaderNames());
            names.removeIf(name -> UNTRUSTED.contains(name.toLowerCase(Locale.ROOT)));
            return Collections.enumeration(names);
        }
    }
}
