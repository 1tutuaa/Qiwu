package com.campusdash.config;

import javax.sql.DataSource;
import org.springframework.beans.factory.InitializingBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;

@Configuration
public class AccountConfiguration {
    @Bean
    PasswordEncoder passwordEncoder() {
        return new BCryptPasswordEncoder(12);
    }

    @Bean
    InitializingBean accountSchema(DataSource dataSource) {
        return () -> {
            var schema = new ResourceDatabasePopulator(new ClassPathResource("auth/schema.sql"));
            schema.setSqlScriptEncoding("UTF-8");
            schema.execute(dataSource);
        };
    }
}
