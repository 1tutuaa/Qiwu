package com.campusdash.it;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.test.context.ActiveProfiles;

import java.util.Map;
import java.util.UUID;

/** Real HTTP + MySQL + JWT authentication contract; run against a dedicated test database. */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = {
            "dash.worker-id=26",
            "dash.mq.enabled=false"
        })
@ActiveProfiles("test")
class AccountLoginIT {
    @Autowired TestRestTemplate rest;
    @Autowired JdbcTemplate jdbc;
    @Autowired PasswordEncoder encoder;

    @org.springframework.test.context.bean.override.mockito.MockitoSpyBean
    com.campusdash.mapper.wallet.WalletMapper wallets;

    private String username() {
        return "account_" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);
    }

    private static final String PASSWORD = "correct-account-password";

    private Map<?, ?> post(String path, Object body) {
        return rest.postForEntity(path, body, Map.class).getBody();
    }

    private Map<?, ?> credentials(String username) {
        return Map.of("username", username, "password", PASSWORD);
    }

    private Map<?, ?> data(Map<?, ?> result) {
        assertEquals("OK", result.get("code"), result.toString());
        return (Map<?, ?>) result.get("data");
    }

    private org.springframework.http.ResponseEntity<Map> get(String path, HttpHeaders headers) {
        return rest.exchange(path, HttpMethod.GET, new HttpEntity<>(headers), Map.class);
    }

    @Test
    void register_login_and_logout_use_verified_database_account() {
        String name = username();
        String userId =
                String.valueOf(
                        data(post("/api/auth/register", credentials(name.toUpperCase())))
                                .get("userId"));
        try {
            String hash =
                    jdbc.queryForObject(
                            "SELECT password_hash FROM shop_user WHERE id=?", String.class, userId);
            assertNotEquals(PASSWORD, hash);
            assertTrue(encoder.matches(PASSWORD, hash));
            assertEquals(
                    name,
                    jdbc.queryForObject(
                            "SELECT username FROM shop_user WHERE id=?", String.class, userId));
            assertEquals(
                    0L,
                    jdbc.queryForObject(
                            "SELECT available+frozen FROM wallet_account WHERE owner_id=? AND"
                                    + " owner_type='USER'",
                            Long.class,
                            userId));
            assertEquals(
                    "USERNAME_EXISTS", post("/api/auth/register", credentials(name)).get("code"));

            Map<?, ?> login = data(post("/api/auth/login", credentials(name)));
            assertEquals(userId, String.valueOf(login.get("userId")));
            var headers = new HttpHeaders();
            headers.setBearerAuth(String.valueOf(login.get("token")));
            assertEquals(
                    userId,
                    String.valueOf(data(get("/api/shop/me", headers).getBody()).get("userId")));
            assertEquals(
                    "0",
                    String.valueOf(
                            data(get("/api/wallet", headers).getBody()).get("availableCents")));
            assertEquals(
                    "OK",
                    rest.exchange(
                                    "/api/auth/logout",
                                    HttpMethod.POST,
                                    new HttpEntity<>(headers),
                                    Map.class)
                            .getBody()
                            .get("code"));
            assertEquals(200, get("/api/shop/me", headers).getStatusCode().value()); // Client logout does not revoke a JWT.
        } finally {
            remove(name);
        }
    }

    @Test
    void credentials_are_required_and_identity_headers_cannot_bypass_login() {
        String name = username();
        data(post("/api/auth/register", credentials(name)));
        try {
            assertEquals(
                    "INVALID_CREDENTIALS",
                    post("/api/auth/login", Map.of("username", name, "password", "wrong-password"))
                            .get("code"));
            assertEquals(
                    "INVALID_CREDENTIALS",
                    post("/api/auth/login", credentials("unknown_account")).get("code"));
            assertEquals(
                    "INVALID_CREDENTIALS",
                    post("/api/auth/login", Map.of("userId", 1001)).get("code"));
            var headers = new HttpHeaders();
            headers.set("X-User-Id", "1001");
            assertEquals(401, get("/api/shop/me", headers).getStatusCode().value());
            jdbc.update("UPDATE shop_user SET enabled=false WHERE username=?", name);
            assertEquals(
                    "INVALID_CREDENTIALS", post("/api/auth/login", credentials(name)).get("code"));
        } finally {
            remove(name);
        }
    }

    @Test
    void registration_rejects_invalid_input_before_creating_account() {
        String name = username();
        assertEquals(
                "INVALID_REQUEST",
                post("/api/auth/register", Map.of("username", name, "password", "short"))
                        .get("code"));
        assertEquals(
                "INVALID_REQUEST",
                post("/api/auth/register", Map.of("username", name, "password", "密".repeat(25)))
                        .get("code"));
        assertEquals("INVALID_REQUEST", post("/api/auth/register", credentials("a")).get("code"));
        assertEquals(
                0,
                jdbc.queryForObject(
                        "SELECT COUNT(*) FROM shop_user WHERE username=?", Integer.class, name));
    }

    @Test
    void wallet_creation_failure_rolls_back_new_account() throws Exception {
        // The trigger belongs only to this isolated test database and is removed even if assertions
        // fail.
        String catalog = jdbc.execute((java.sql.Connection c) -> c.getCatalog());
        assertTrue(catalog.contains("test"), "This integration test requires a test database");
        String name = username();
        org.mockito.Mockito.doThrow(
                        new org.springframework.dao.DataIntegrityViolationException(
                                "wallet write failure"))
                .when(wallets)
                .insert(org.mockito.ArgumentMatchers.any(com.campusdash.entity.wallet.WalletAccount.class));
        try {
            assertNotEquals("OK", post("/api/auth/register", credentials(name)).get("code"));
            assertEquals(
                    0,
                    jdbc.queryForObject(
                            "SELECT COUNT(*) FROM shop_user WHERE username=?",
                            Integer.class,
                            name));
        } finally {
            org.mockito.Mockito.reset(wallets);
            remove(name);
        }
    }

    private void remove(String name) {
        jdbc.update(
                "DELETE FROM wallet_account WHERE owner_type='USER' AND owner_id IN (SELECT id FROM"
                        + " shop_user WHERE username=?)",
                name);
        jdbc.update("DELETE FROM shop_user WHERE username=?", name);
    }
}
