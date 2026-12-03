package com.campusdash.interceptor;

import static org.junit.jupiter.api.Assertions.*;

import com.campusdash.context.CurrentUser;
import com.campusdash.dto.commerce.CommerceAdmissionDecision;
import com.campusdash.service.commerce.CommerceAdmissionService;

import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

class CommerceAdmissionInterceptorTest {

    @Test
    void uses_authenticated_buyer_and_read_recovery_never_spends_write_budget() throws Exception {
        CommerceAdmissionService admission =
                buyer -> {
                    assertEquals(1001, buyer);
                    return new CommerceAdmissionDecision(false, false, 1001);
                };
        var interceptor =
                com.campusdash.support.TestBeans.create(
                        CommerceAdmissionInterceptor.class, new String[] {"admission"}, admission);
        var request = new MockHttpServletRequest("POST", "/api/shop/flash-sales/42/requests");
        request.addHeader("X-User-Id", "9999");
        request.setAttribute(CurrentUser.ATTR, 1001L);
        RequestContextHolder.setRequestAttributes(new ServletRequestAttributes(request));
        try {
            var response = new MockHttpServletResponse();
            assertFalse(interceptor.preHandle(request, response, null));
            assertEquals(429, response.getStatus());
            assertEquals("2", response.getHeader("Retry-After"));
            CommerceAdmissionService noCalls =
                    b -> {
                        throw new AssertionError("恢复查询不扣写额度");
                    };
            assertTrue(
                    com.campusdash.support.TestBeans.create(
                                    CommerceAdmissionInterceptor.class,
                                    new String[] {"admission"},
                                    noCalls)
                            .preHandle(
                                    new MockHttpServletRequest(
                                            "GET", "/api/shop/order-requests/test-key"),
                                    new MockHttpServletResponse(),
                                    null));
        } finally {
            RequestContextHolder.resetRequestAttributes();
        }
    }
}
