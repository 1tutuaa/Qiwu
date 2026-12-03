package com.campusdash.interceptor;

import com.campusdash.context.CurrentUser;
import com.campusdash.service.auth.AuthService;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import org.springframework.web.method.HandlerMethod;

/** 认证拦截器：验证 Bearer token，将用户身份写入当前请求。 */
@Component
public class AuthInterceptor implements HandlerInterceptor {

    @Autowired private AuthService authService;

    @Override
    public boolean preHandle(HttpServletRequest req, HttpServletResponse resp, Object handler) {
        boolean guestRead = "GET".equals(req.getMethod()) && handler instanceof HandlerMethod method
                && method.hasMethodAnnotation(GuestRead.class);
        String auth = req.getHeader("Authorization");
        Long userId = auth != null && auth.startsWith("Bearer ")
                ? authService.resolve(auth.substring(7).trim()).orElse(null)
                : null;
        if (userId == null || userId <= 0) {
            if (guestRead) return true;
            resp.setStatus(401);
            return false;
        }
        // 每次有效访问都从当前时间重新计算有效期，退出请求无需再发令牌。
        if (!req.getRequestURI().equals(req.getContextPath() + "/api/auth/logout")) {
            resp.setHeader("X-Renewed-Token", authService.login(userId));
            resp.setHeader("Cache-Control", "no-store");
        }
        req.setAttribute(CurrentUser.ATTR, userId);
        return true;
    }
}
