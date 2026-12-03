package com.campusdash.config;

import com.campusdash.interceptor.AuthInterceptor;

import jakarta.annotation.PostConstruct;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.servlet.config.annotation.CorsRegistry;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

import java.util.List;

@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
@Configuration
public class WebConfig implements WebMvcConfigurer {

    @Autowired private AuthInterceptor authInterceptor;

    private List<String> corsOrigins;

    @Autowired private com.campusdash.interceptor.CommerceAdmissionInterceptor commerceAdmission;

    @Override
    public void addInterceptors(InterceptorRegistry registry) {
        //校验登录，确定用户是谁
        registry.addInterceptor(authInterceptor)
                .addPathPatterns("/api/**")
                . // 注册与登录不需要已有会话；健康检查供前端探测
                excludePathPatterns(
                        "/api/auth/login", "/api/auth/register", "/api/health");
        // 登录校验通过后，按买家检查秒杀提交频率。
        registry.addInterceptor(commerceAdmission).addPathPatterns("/api/shop/flash-sales/{id}/requests");
    }

    @Override
    public void configureContentNegotiation(
            org.springframework.web.servlet.config.annotation.ContentNegotiationConfigurer
                    configurer) {
        configurer.defaultContentType(org.springframework.http.MediaType.APPLICATION_JSON);
    }

    @Override
    public void addCorsMappings(CorsRegistry registry) {
        registry.addMapping("/api/**")
                .allowedOrigins(corsOrigins.toArray(new String[0]))
                .allowedMethods("GET", "POST", "PUT", "DELETE", "OPTIONS")
                .allowedHeaders("*")
                .exposedHeaders("Retry-After", "X-Renewed-Token")
                .allowCredentials(true);
    }

    @Value("${dash.web.cors-origins:http://localhost:5174}")
    private String configuredCorsOrigins;

    @PostConstruct
    private void initializeDependencies() {
        this.corsOrigins = List.of(configuredCorsOrigins.split(","));
    }
}
