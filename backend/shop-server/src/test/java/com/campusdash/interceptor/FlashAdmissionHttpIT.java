package com.campusdash.interceptor;

import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.service.auth.AuthService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties = {"dash.mq.enabled=false",
        "shop.flash.window-ms=10000"})
@ActiveProfiles("test")
@AutoConfigureMockMvc
class FlashAdmissionHttpIT {
    @Autowired MockMvc mvc;
    @Autowired AuthService auth;
    @Autowired SnowflakeIdGenerator ids;

    @Test
    void onlyAuthenticatedFlashSubmissionsSpendTheBuyersWindow() throws Exception {
        long buyer = ids.nextId();
        String token = auth.login(buyer);
        String url = "/api/shop/flash-sales/" + ids.nextId() + "/requests";
        mvc.perform(post(url).header("X-User-Id", buyer)).andExpect(status().isUnauthorized());
        for (int i = 0; i < 5; i++) {
            mvc.perform(post(url).header("Authorization", "Bearer " + token)
                            .header("Idempotency-Key", "same-click").contentType("application/json")
                            .content("{\"address\":\"测试地址\"}"))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.code").value("FLASH_NOT_READY"));
        }
        mvc.perform(post("/api/shop/flash-sales/1/requests").header("Authorization", "Bearer " + token)
                        .header("X-User-Id", "123"))
                .andExpect(status().isTooManyRequests()).andExpect(header().exists("Retry-After"))
                .andExpect(jsonPath("$.code").value("RATE_LIMITED"));
        mvc.perform(get("/api/shop/flash-sales/requests/1").header("Authorization", "Bearer " + token))
                .andExpect(status().isOk());
        mvc.perform(post("/api/shop/orders").header("Authorization", "Bearer " + token)
                        .header("Idempotency-Key", "test-order").contentType("application/json")
                        .content("{\"quoteId\":\"not-a-real-quote\"}"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.code").value("QUOTE_NOT_FOUND"));
    }
}
