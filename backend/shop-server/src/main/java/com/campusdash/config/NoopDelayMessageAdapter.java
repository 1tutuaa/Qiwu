package com.campusdash.config;

import com.campusdash.integration.messaging.DelayMessageService;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.time.Instant;

/** 关闭 MQ 时由 Worker 扫描到期订单。 */
@Component
@ConditionalOnProperty(name = "dash.mq.enabled", havingValue = "false", matchIfMissing = true)
public class NoopDelayMessageAdapter implements DelayMessageService {

    private static final Logger log = LoggerFactory.getLogger(NoopDelayMessageAdapter.class);

    @Override
    public void send(String topic, String msgKey, String payload, Instant deliverAt) {
        log.debug(
                "未启用 MQ，由 Worker 扫描到期订单 msgKey={} deliverAt={}",
                msgKey,
                deliverAt);
    }
}
