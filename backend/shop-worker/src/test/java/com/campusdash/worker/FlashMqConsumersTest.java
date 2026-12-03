package com.campusdash.worker;

import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;

import com.campusdash.service.flash.FlashRedisService;
import com.campusdash.service.flash.FlashRedisService.Delivery;
import com.campusdash.service.flash.FlashSaleService;
import org.junit.jupiter.api.Test;

class FlashMqConsumersTest {
    @Test
    void forwarder_only_acknowledges_an_entry_after_broker_accepts_it() throws Exception {
        var streams = mock(FlashRedisService.class);
        var producer = mock(org.apache.rocketmq.client.apis.producer.Producer.class);
        var provider = org.apache.rocketmq.client.apis.ClientServiceProvider.loadService();
        var item = new Delivery("1-0", 101);
        when(streams.readyActivities()).thenReturn(java.util.Set.of("1"));
        var claim = new FlashRedisService.Claim(item, "60000");
        when(streams.claimBatch(1)).thenReturn(java.util.List.of(claim));
        when(producer.send(any(org.apache.rocketmq.client.apis.message.Message.class)))
                .thenThrow(new IllegalStateException("offline")).thenReturn(mock(org.apache.rocketmq.client.apis.producer.SendReceipt.class));
        var forwarder = new FlashOutboxForwarder(streams, producer, provider);
        forwarder.poll();
        verify(streams).forwardingFailed(1, claim);
        verify(streams, never()).forwarded(1, item);
        forwarder.poll();
        verify(streams).forwarded(1, item);
    }

    @Test
    void malformed_dead_letter_remains_visible_to_an_operator_without_blocking_later_records() {
        var streams = mock(FlashRedisService.class);
        var consumers = new FlashMqConsumers(streams, mock(FlashSaleService.class), "localhost:9876");
        var msg = new org.apache.rocketmq.common.message.MessageExt();
        msg.setMsgId("id-to-look-up");
        msg.setBody("{}".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        consumers.review(msg);
        verify(streams).recordUnreadable("id-to-look-up");
    }

    @Test
    void order_failure_requests_broker_retry_and_only_dlq_listener_registers_review() {
        var streams = mock(FlashRedisService.class);
        var flash = mock(FlashSaleService.class);
        var record = new Delivery("1-0", 101);
        var msg = new org.apache.rocketmq.common.message.MessageExt();
        msg.setBody(new FlashOrderMessage(1, record).encode());
        msg.setReconsumeTimes(3);
        doThrow(new IllegalStateException("缺少抢购申请回执")).when(flash).consume(1, record);
        var consumers = new FlashMqConsumers(streams, flash, "localhost:9876");
        assertFalse(consumers.consume(msg));
        verify(streams).noteFailure(1, record, 4, "REQUEST", "缺少抢购申请回执");
        verify(streams, never()).receiveDeadLetter(anyLong(), any(), anyInt());
        consumers.review(msg);
        verify(streams).receiveDeadLetter(1, record, 4);
    }

    @Test
    void wrapped_sql_connection_failure_is_infrastructure_but_constraint_error_is_per_request() {
        var offline = FlashMqConsumers.classify(new RuntimeException("mapper",
                new java.sql.SQLException("unavailable", "08S01")));
        assertTrue(offline.infrastructure());
        assertTrue(offline.reason().contains("08S01"));
        var invalid = FlashMqConsumers.classify(new RuntimeException("mapper",
                new java.sql.SQLIntegrityConstraintViolationException("private SQL values", "23000", 1062)));
        assertFalse(invalid.infrastructure());
        assertTrue(invalid.reason().contains("23000"));
        assertFalse(invalid.reason().contains("private"));
    }
}
