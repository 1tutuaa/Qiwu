package com.campusdash.service.impl.auth;

import io.jsonwebtoken.Jwts;
import java.util.Base64;
import java.util.Date;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class JwtAuthServiceTest {
    @Test
    void signedTokensValidateLocallyAndRequireExpiryIssuerAndSignature() {
        var key = Jwts.SIG.HS256.key().build();
        var encoded = Base64.getEncoder().encodeToString(key.getEncoded());
        var a = new JwtAuthService(encoded, 15, false);
        var b = new JwtAuthService(encoded, 15, false);
        var token = a.login(42);
        assertNotEquals(token, a.login(42));
        assertEquals(Optional.of(42L), b.resolve(token));
        assertTrue(new JwtAuthService("", 15, true).resolve(token).isEmpty());
        assertThrows(IllegalArgumentException.class, () -> new JwtAuthService("", 15, false));
        assertTrue(b.resolve("old-opaque-token").isEmpty());
        assertTrue(b.resolve(Jwts.builder().subject("42").issuer("qiwu-shop").signWith(key).compact()).isEmpty());
        assertTrue(b.resolve(Jwts.builder().subject("42").issuer("qiwu-shop")
                .expiration(new Date(1)).signWith(key).compact()).isEmpty());
        assertTrue(b.resolve(Jwts.builder().subject("42").issuer("another-service")
                .expiration(new Date(System.currentTimeMillis()+60000)).signWith(key).compact()).isEmpty());
    }
}
