package com.campusdash.worker;

import com.campusdash.service.flash.FlashRedisService;
import org.apache.rocketmq.client.apis.ClientServiceProvider;
import org.apache.rocketmq.client.apis.producer.Producer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name = "dash.mq.enabled", havingValue = "true")
public class FlashOutboxForwarder {
    private static final Logger log = LoggerFactory.getLogger(FlashOutboxForwarder.class);
    private final FlashRedisService outbox;
    private final Producer producer;
    private final ClientServiceProvider provider;

    public FlashOutboxForwarder(FlashRedisService outbox, Producer producer, ClientServiceProvider provider) {
        this.outbox = outbox;
        this.producer = producer;
        this.provider = provider;
    }

    @Scheduled(fixedDelayString = "${shop.flash.outbox-poll-ms:${shop.flash.stream-poll-ms:50}}")
    public void poll() {
        for (String id : outbox.readyActivities()) {
            long activity = Long.parseLong(id);
            for (var claim : outbox.claimBatch(activity)) {
                var delivery = claim.delivery();
                try {
                    var message = provider.newMessageBuilder().setTopic(FlashMqConsumers.TOPIC)
                            .setKeys(Long.toString(delivery.requestId()))
                            .setBody(new FlashOrderMessage(activity, delivery).encode()).build();
                    producer.send(message);
                    outbox.forwarded(activity, delivery);
                } catch (Exception failure) {
                    log.error("转发结果待确认，记录发件箱发送异常 activityId={} requestId={}",
                            activity, delivery.requestId(), failure);
                    outbox.forwardingFailed(activity, claim);
                }
            }
        }
    }
}
