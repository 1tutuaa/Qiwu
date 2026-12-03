package com.campusdash.filter;


import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.util.UUID;

/** 运行 ID 只用于诊断，不是身份或授权；不记录请求体、令牌、地址和 query string。 */
@Component
public class CommerceTraceFilter extends OncePerRequestFilter {
    private static final Logger log = LoggerFactory.getLogger(CommerceTraceFilter.class);

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return !request.getRequestURI().startsWith("/api/shop/");
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String supplied = request.getHeader("X-Request-Id");
        String trace =
                supplied != null && supplied.matches("[a-f0-9]{32}")
                        ? supplied
                        : UUID.randomUUID().toString().replace("-", "");
        response.setHeader("X-Request-Id", trace);
        long started = System.nanoTime();
        try {
            chain.doFilter(request, response);
        } finally {
            log.info(
                    "shop request_id={} method={} path={} status={} elapsed_ms={}",
                    trace,
                    request.getMethod(),
                    request.getRequestURI(),
                    response.getStatus(),
                    (System.nanoTime() - started) / 1000000);
        }
    }
}
