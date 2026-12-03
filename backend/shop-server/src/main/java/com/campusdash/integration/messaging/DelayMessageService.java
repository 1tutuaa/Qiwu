package com.campusdash.integration.messaging;

import java.time.Instant;

/** 投递订单超时定时消息；消息业务键为 shop-timeout:{orderId}。 */
public interface DelayMessageService {
    void send(String topic, String msgKey, String payload, Instant deliverAt);
}
