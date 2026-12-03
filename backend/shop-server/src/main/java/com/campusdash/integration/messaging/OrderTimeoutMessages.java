package com.campusdash.integration.messaging;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.time.Instant;

@Service
public class OrderTimeoutMessages {
    private static final Logger log = LoggerFactory.getLogger(OrderTimeoutMessages.class);
    private final DelayMessageService messages;
    private final String topic;

    public OrderTimeoutMessages(DelayMessageService messages,
            @Value("${shop.mq.topic:shop-payment-timeout}") String topic) {
        this.messages = messages;
        this.topic = topic;
    }

    /** 订单所在的事务提交后才通知 MQ；投递失败的订单仍可按 expires_at 扫出。 */
    public void sendAfterCommit(long orderId, long expiresAt) {
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override
            public void afterCommit() {
                try {
                    messages.send(topic, "shop-timeout:" + orderId, "{\"orderId\":\"" + orderId + "\"}",
                            Instant.ofEpochMilli(expiresAt));
                } catch (RuntimeException unavailable) {
                    log.warn("订单已提交，超时消息投递失败，等待扫描关单 orderId={}", orderId, unavailable);
                }
            }
        });
    }
}
