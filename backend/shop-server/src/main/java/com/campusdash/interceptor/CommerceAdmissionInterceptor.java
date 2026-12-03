package com.campusdash.interceptor;

import com.campusdash.context.CurrentUser;
import com.campusdash.service.commerce.CommerceAdmissionService;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

/** 仅注册在秒杀提交路径，位于鉴权之后；用户 ID 来自已验证的会话。 */
@Component
public class CommerceAdmissionInterceptor implements HandlerInterceptor {

    @Autowired private CommerceAdmissionService admission;

    public boolean preHandle(
            HttpServletRequest request, HttpServletResponse response, Object handler)
            throws Exception {
        if (!request.getMethod().equals("POST")) return true;
        var decision = admission.checkBuyer(CurrentUser.get());
        if (decision.allowed()) return true;
        response.setStatus(decision.unavailable() ? 503 : 429);
        response.setHeader(
                "Retry-After", String.valueOf(Math.max(1, (decision.retryMillis() + 999) / 1000)));
        response.setContentType("application/json;charset=UTF-8");
        String code = decision.unavailable() ? "RATE_LIMIT_UNAVAILABLE" : "RATE_LIMITED";
        String message = decision.unavailable() ? "暂时无法核对抢购频率，请稍后重试" : "抢购请求过于频繁，请保留原申请号稍后重试";
        response.getWriter().write("{\"code\":\"" + code + "\",\"message\":\"" + message + "\",\"data\":null}");
        return false;
    }
}
