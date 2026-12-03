package com.campusdash.config;

import com.campusdash.service.flash.FlashSaleService;

import org.springframework.boot.ApplicationRunner;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.*;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;

import javax.sql.DataSource;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import com.campusdash.dto.flash.FlashPublishRequest;
import com.campusdash.mapper.flash.FlashActivityMapper;
import com.campusdash.mapper.commerce.CheckoutMapper;

@Configuration
@ConditionalOnProperty(name = "shop.flash.demo-enabled", havingValue = "true")
public class FlashDemoConfiguration {
    @Bean
    ApplicationRunner flashDemo(DataSource dataSource, FlashSaleService flash,
                                FlashActivityMapper activities, CheckoutMapper clock) {
        return args -> {
            var p = new ResourceDatabasePopulator(new ClassPathResource("commerce/flash-demo.sql"));
            p.setSqlScriptEncoding("UTF-8");
            p.execute(dataSource);
            long id = 8800000001L;
            var existing = activities.selectById(id);
            Instant now = Instant.ofEpochMilli(clock.now());
            if (existing != null && (existing.getStatus().equals("CLOSED") || !existing.getEndsAt().isAfter(now)))
                return;
            Instant start = now.truncatedTo(ChronoUnit.DAYS);
            var body = existing == null
                    ? new FlashPublishRequest("限量体验活动（演示）", "HK-FLASH-DEMO", 100, 20,
                            start, start.plus(7, ChronoUnit.DAYS))
                    : FlashPublishRequest.from(existing);
            flash.publishActivity(id, body);
        };
    }
}
