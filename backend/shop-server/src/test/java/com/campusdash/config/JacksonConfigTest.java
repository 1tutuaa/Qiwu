package com.campusdash.config;
import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;
import org.springframework.http.converter.json.Jackson2ObjectMapperBuilder;
import java.time.Instant;
import java.util.Map;
class JacksonConfigTest {
    @Test void snowflake_ids_and_instant_timestamps_serialize_together() throws Exception {
        var builder=Jackson2ObjectMapperBuilder.json();
        new JacksonConfig().longToStringCustomizer().customize(builder);
        var mapper=builder.build();
        var node=mapper.readTree(mapper.writeValueAsString(Map.of("id",215731113107132416L,"startsAt",Instant.parse("2026-11-06T12:00:00Z"))));
        assertTrue(node.get("id").isTextual());assertEquals("215731113107132416",node.get("id").asText());
        assertEquals("2026-11-06T12:00:00Z",node.get("startsAt").asText());
    }
}
