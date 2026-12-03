package com.campusdash.worker;

import com.campusdash.common.SnowflakeIdGenerator;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class WorkerBeans {

    /** 与在线服务使用不同的雪花节点编号，避免生成重复 ID。 */
    @Bean
    public SnowflakeIdGenerator snowflakeIdGenerator(@Value("${dash.worker-id:2}") long workerId) {
        return new SnowflakeIdGenerator(workerId);
    }
}
