package com.campusdash.filter;

import com.campusdash.config.EntryCorsConfiguration;
import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.ImportAutoConfiguration;
import org.springframework.boot.autoconfigure.context.PropertyPlaceholderAutoConfiguration;
import org.springframework.boot.autoconfigure.web.servlet.DispatcherServletAutoConfiguration;
import org.springframework.boot.autoconfigure.web.servlet.ServletWebServerFactoryAutoConfiguration;
import org.springframework.boot.autoconfigure.web.servlet.WebMvcAutoConfiguration;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.web.servlet.context.ServletWebServerApplicationContext;
import org.springframework.context.annotation.Import;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.PostMapping;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class EntryProtectionHttpIT {
    @TestConfiguration(proxyBeanMethods = false)
    @Import({EntryProtectionFilter.class, EntryCorsConfiguration.class, Health.class})
    @ImportAutoConfiguration({PropertyPlaceholderAutoConfiguration.class, ServletWebServerFactoryAutoConfiguration.class,
            DispatcherServletAutoConfiguration.class, WebMvcAutoConfiguration.class})
    static class Fixture {}

    @org.springframework.boot.test.context.TestComponent
    @RestController
    static class Health {
        @GetMapping("/api/health")
        String health() { return "ok"; }

        @PostMapping("/api/shop/flash-sales/{id}/requests")
        String submit() { return "accepted"; }
    }

    @Test
    void corsAndThrottlingApplyAtTheServletPort() throws Exception {
        try (var context = (ServletWebServerApplicationContext) new SpringApplicationBuilder(Fixture.class)
                .run("--server.port=0", "--server.address=127.0.0.1", "--dash.entry.flash-rate=1",
                        "--dash.entry.flash-capacity=1", "--dash.web.cors-origins=http://localhost:5174")) {
            String base = "http://127.0.0.1:" + context.getWebServer().getPort();
            var client = HttpClient.newHttpClient();
            var text = HttpResponse.BodyHandlers.ofString();
            var health = HttpRequest.newBuilder(URI.create(base + "/api/health")).GET().build();
            assertEquals("ok", client.send(health, text).body());

            var builder = HttpRequest.newBuilder(URI.create(base + "/api/shop/flash-sales/5/requests"))
                    .header("Origin", "http://localhost:5174");
            var preflight = builder.copy().header("Access-Control-Request-Method", "POST")
                    .header("Access-Control-Request-Headers", "Idempotency-Key")
                    .method("OPTIONS", HttpRequest.BodyPublishers.noBody()).build();
            assertEquals(200, client.send(preflight, text).statusCode());
            var submit = builder.POST(HttpRequest.BodyPublishers.noBody()).build();
            assertEquals("accepted", client.send(submit, text).body());
            var refused = client.send(submit, text);
            assertEquals(429, refused.statusCode());
            assertEquals("1", refused.headers().firstValue("Retry-After").orElseThrow());
            assertEquals("http://localhost:5174", refused.headers().firstValue("Access-Control-Allow-Origin").orElseThrow());
            assertTrue(refused.body().contains("RATE_LIMITED"));
            assertEquals("ok", client.send(health, text).body());
        }
    }
}
