package com.campusdash.service.impl.auth;

import com.campusdash.service.auth.AuthService;
import io.jsonwebtoken.Claims;
import io.jsonwebtoken.JwtException;
import io.jsonwebtoken.JwtParser;
import io.jsonwebtoken.Jwts;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.crypto.SecretKey;
import javax.crypto.spec.SecretKeySpec;
import java.time.Instant;
import java.util.Base64;
import java.util.Date;
import java.util.Optional;
import java.util.UUID;

@Component
public class JwtAuthService implements AuthService {
    private static final String ISSUER = "qiwu-shop";
    private final SecretKey key;
    private final JwtParser parser;
    private final int minutes;

    public JwtAuthService(@Value("${dash.auth.jwt-secret:}") String secret,
                          @Value("${dash.auth.jwt-ttl-minutes:15}") int minutes,
                          @Value("${dash.auth.ephemeral-key:false}") boolean ephemeral) {
        if (minutes < 1 || minutes > 60) throw new IllegalArgumentException("JWT TTL must be 1..60 minutes");
        if (secret.isBlank() && ephemeral) {
            key = Jwts.SIG.HS256.key().build();
        } else {
            byte[] raw = Base64.getDecoder().decode(secret);
            if (raw.length != 32) throw new IllegalArgumentException("Set DASH_JWT_SECRET to 32 random bytes in Base64");
            key = new SecretKeySpec(raw, "HmacSHA256");
        }
        this.minutes = minutes;
        parser = Jwts.parser().verifyWith(key).requireIssuer(ISSUER)
                .sig().clear().add(Jwts.SIG.HS256).and().build();
    }

    public String login(long userId) {
        Instant now = Instant.now();
        return Jwts.builder().issuer(ISSUER).subject(Long.toString(userId)).id(UUID.randomUUID().toString())
                .issuedAt(Date.from(now)).expiration(Date.from(now.plusSeconds(minutes * 60L)))
                .signWith(key, Jwts.SIG.HS256).compact();
    }

    public Optional<Long> resolve(String token) {
        if (token == null || token.isBlank()) return Optional.empty();
        try {
            Claims claims = parser.parseSignedClaims(token).getPayload();
            if (claims.getExpiration() == null) return Optional.empty();
            long userId = Long.parseLong(claims.getSubject());
            return userId > 0 ? Optional.of(userId) : Optional.empty();
        } catch (JwtException | IllegalArgumentException invalid) {
            return Optional.empty();
        }
    }
}
