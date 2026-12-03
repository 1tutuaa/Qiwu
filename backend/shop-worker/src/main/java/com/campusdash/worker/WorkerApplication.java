package com.campusdash.worker;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.transaction.annotation.EnableTransactionManagement;

/** 商城后台任务：订单超时关闭、ZSet 发件箱转发、RocketMQ 抢购建单与死信交接和活动维护。 */
@SpringBootApplication
@ComponentScan(
        basePackages = {
            "com.campusdash.worker",
            "com.campusdash.service",
            "com.campusdash.mapper",
            "com.campusdash.integration",
            "com.campusdash.config",
            "com.campusdash.service.impl"
        })
@EnableScheduling
@EnableTransactionManagement
public class WorkerApplication {

    public static void main(String[] args) {
        SpringApplication.run(WorkerApplication.class, args);
    }
}
