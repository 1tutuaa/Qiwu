package com.campusdash.worker;

import com.campusdash.service.flash.FlashRedisService.Delivery;
import com.fasterxml.jackson.databind.ObjectMapper;

record FlashOrderMessage(long activityId, Delivery delivery) {
    private static final ObjectMapper JSON = new ObjectMapper();

    FlashOrderMessage {
        if (activityId <= 0 || delivery == null || delivery.requestId() <= 0 || delivery.action() == null
                || delivery.entryId() == null || !delivery.entryId().matches("[0-9]{1,20}-[0-9]{1,20}"))
            throw new IllegalArgumentException("无效的秒杀建单消息");
    }

    byte[] encode() {
        try { return JSON.writeValueAsBytes(this); }
        catch (java.io.IOException e) { throw new IllegalStateException("无法编码建单消息", e); }
    }

    static FlashOrderMessage decode(byte[] bytes) {
        try {
            var message = JSON.readValue(bytes, FlashOrderMessage.class);
            if (message == null) throw new IllegalArgumentException("建单消息为空");
            return message;
        }
        catch (java.io.IOException e) { throw new IllegalArgumentException("无法解码建单消息", e); }
    }
}
