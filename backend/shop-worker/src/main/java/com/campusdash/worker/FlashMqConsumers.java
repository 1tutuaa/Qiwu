package com.campusdash.worker;

import com.campusdash.service.flash.FlashRedisService;
import com.campusdash.service.flash.FlashSaleService;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.MessageExt;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.dao.TransientDataAccessException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.stereotype.Component;

import java.sql.SQLException;
import java.sql.SQLRecoverableException;
import java.sql.SQLTransientException;

@Component
@ConditionalOnProperty(name = "dash.mq.enabled", havingValue = "true")
public class FlashMqConsumers {
    static final String GROUP = "shop-flash-build-worker";
    static final String TOPIC = "shop-flash-build";
    private static final Logger log = LoggerFactory.getLogger(FlashMqConsumers.class);
    private final FlashRedisService streams;
    private final FlashSaleService flash;
    private final String nameserver;
    private DefaultMQPushConsumer orders;
    private DefaultMQPushConsumer reviews;

    public FlashMqConsumers(FlashRedisService streams, FlashSaleService flash,
            @Value("${shop.flash.nameserver:${NAMESRV_ADDR:127.0.0.1:9876}}") String nameserver) {
        this.streams = streams;
        this.flash = flash;
        this.nameserver = nameserver;
    }

    private DefaultMQPushConsumer subscriber(String group, String topic) throws Exception {
        var client = new DefaultMQPushConsumer(group);
        client.setNamesrvAddr(nameserver);
        client.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        client.setConsumeThreadMin(2);
        client.setConsumeThreadMax(8);
        client.setConsumeMessageBatchMaxSize(1);
        client.subscribe(topic, "*");
        return client;
    }

    @PostConstruct
    public void start() throws Exception {
        try {
            reviews = subscriber("shop-flash-review-worker", "%DLQ%" + GROUP);
            // 待办存储不可用时保留消费位置，恢复后再登记。
            reviews.setMaxReconsumeTimes(Integer.MAX_VALUE);
            reviews.registerMessageListener((MessageListenerOrderly) (batch, ctx) -> {
                try {
                    for (var msg : batch) review(msg);
                    return ConsumeOrderlyStatus.SUCCESS;
                } catch (Exception failure) {
                    log.error("死信交接未完成 msgId={}", batch.getFirst().getMsgId(), failure);
                    return ConsumeOrderlyStatus.SUSPEND_CURRENT_QUEUE_A_MOMENT;
                }
            });
            reviews.start();
            orders = subscriber(GROUP, TOPIC);
            orders.setMaxReconsumeTimes(3);
            orders.registerMessageListener((MessageListenerConcurrently) (batch, ctx) -> {
                for (var msg : batch) {
                    if (!consume(msg)) return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
                return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
            });
            orders.start();
        } catch (Exception failure) {
            stop();
            throw failure;
        }
    }

    boolean consume(MessageExt msg) {
        FlashOrderMessage order = null;
        try {
            order = FlashOrderMessage.decode(msg.getBody());
            flash.consume(order.activityId(), order.delivery());
            return true;
        } catch (RuntimeException failure) {
            log.error("建单消费失败，交给 RocketMQ 重投 msgId={} reconsumeTimes={}",
                    msg.getMsgId(), msg.getReconsumeTimes(), failure);
            if (order != null) {
                var cause = classify(failure);
                try {
                    streams.noteFailure(order.activityId(), order.delivery(), msg.getReconsumeTimes() + 1,
                            cause.infrastructure() ? "INFRASTRUCTURE" : "REQUEST", cause.reason());
                } catch (RuntimeException unavailable) {
                    log.warn("保存失败原因暂不可用 msgId={}", msg.getMsgId(), unavailable);
                }
            }
            return false;
        }
    }

    void review(MessageExt msg) {
        FlashOrderMessage order;
        try {
            order = FlashOrderMessage.decode(msg.getBody());
        } catch (IllegalArgumentException malformed) {
            streams.recordUnreadable(msg.getMsgId());
            log.error("无法解析的 MQ 死信已交人工 msgId={}", msg.getMsgId(), malformed);
            return;
        }
        streams.receiveDeadLetter(order.activityId(), order.delivery(), msg.getReconsumeTimes() + 1);
    }

    @PreDestroy
    public void stop() {
        if (orders != null) orders.shutdown();
        if (reviews != null) reviews.shutdown();
    }

    record Failure(boolean infrastructure, String reason) {}

    /** 包装异常常来自 MyBatis/Spring。管理接口只保存原因分类和错误码，详细堆栈留在日志。 */
    static Failure classify(RuntimeException error) {
        boolean unavailable = false;
        SQLException sql = null;
        Throwable root = error;
        for (Throwable cause = error; cause != null; cause = cause.getCause()) {
            root = cause;
            if (cause instanceof SQLException ex) {
                sql = ex;
                String state = ex.getSQLState();
                unavailable |= state != null && state.startsWith("08");
            }
            unavailable |= cause instanceof CannotCreateTransactionException
                    || cause instanceof DataAccessResourceFailureException
                    || cause instanceof TransientDataAccessException
                    || cause instanceof SQLTransientException || cause instanceof SQLRecoverableException;
        }
        String type = root.getClass().getSimpleName();
        String detail = sql == null ? type : "SQLState=" + sql.getSQLState() + ", code=" + sql.getErrorCode();
        if (unavailable) return new Failure(true, "依赖连接或事务暂不可用 (" + detail + ")");
        if (sql != null) return new Failure(false, "数据库操作失败 (" + detail + ")");
        if ("缺少抢购申请回执".equals(root.getMessage())) return new Failure(false, "缺少抢购申请回执");
        return new Failure(false, "申请处理异常 (" + type + ")");
    }
}
