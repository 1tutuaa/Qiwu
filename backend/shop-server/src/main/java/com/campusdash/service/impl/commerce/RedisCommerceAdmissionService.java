package com.campusdash.service.impl.commerce;

import com.campusdash.dto.commerce.CommerceAdmissionDecision;
import com.campusdash.service.commerce.CommerceAdmissionService;

import jakarta.annotation.PostConstruct;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.UUID;

/** 同一买家跨活动共用一个秒杀滑动窗口，Lua 原子完成清理、计数和登记。 */
@Component
public class RedisCommerceAdmissionService implements CommerceAdmissionService {

    private static final DefaultRedisScript<List> SCRIPT = new DefaultRedisScript<>();

    static {
        SCRIPT.setLocation(new ClassPathResource("lua/buyer-rate-limit.lua"));
        SCRIPT.setResultType(List.class);
    }

    @Autowired private StringRedisTemplate redis;

    @Value("${shop.flash.window-ms:1000}")
    private int windowMillis;

    @Value("${shop.flash.requests-per-window:5}")
    private int limit;

    @Override
    public CommerceAdmissionDecision checkBuyer(long buyer) {
        try {
            var values =
                    redis.execute(
                            SCRIPT,
                            List.of("shop:flash:rate:buyer:" + buyer),
                            String.valueOf(windowMillis), String.valueOf(limit), UUID.randomUUID().toString());
            if (values == null) return new CommerceAdmissionDecision(false, true, 1000);
            return new CommerceAdmissionDecision(
                    ((Number) values.get(0)).longValue() == 1,
                    false,
                    ((Number) values.get(1)).longValue());
        } catch (RuntimeException e) {
            return new CommerceAdmissionDecision(false, true, 1000);
        }
    }

    @PostConstruct
    private void initializeDependencies() {
        if (windowMillis < 1 || limit < 1)
            throw new IllegalArgumentException("秒杀窗口时长和放行次数必须为正数");
    }
}
