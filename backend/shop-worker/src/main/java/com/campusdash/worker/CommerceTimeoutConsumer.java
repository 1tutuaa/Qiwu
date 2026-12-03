package com.campusdash.worker;

import com.campusdash.service.commerce.OrderCloseService;

import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;

import org.apache.rocketmq.client.apis.ClientConfiguration;
import org.apache.rocketmq.client.apis.ClientServiceProvider;
import org.apache.rocketmq.client.apis.consumer.ConsumeResult;
import org.apache.rocketmq.client.apis.consumer.FilterExpression;
import org.apache.rocketmq.client.apis.consumer.FilterExpressionType;
import org.apache.rocketmq.client.apis.consumer.PushConsumer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.util.Collections;

/** 消费付款超时定时消息；关闭操作与扫描共用同一个事务服务。 */
@Component
@ConditionalOnProperty(name = "dash.mq.enabled", havingValue = "true")
public class CommerceTimeoutConsumer {

    private static final Logger log = LoggerFactory.getLogger(CommerceTimeoutConsumer.class);

    @Autowired private ClientServiceProvider provider;

    @Autowired private ClientConfiguration configuration;

    @Autowired private OrderCloseService closeOrderUseCase;

    @Value("${shop.mq.topic:shop-payment-timeout}")
    private String topic;

    @Value("${shop.mq.group:shop-payment-timeout-consumer}")
    private String group;

    private PushConsumer consumer;

    @PostConstruct
    public void start() throws Exception {
        consumer =
                provider.newPushConsumerBuilder()
                        .setClientConfiguration(configuration)
                        .setConsumerGroup(group)
                        .setSubscriptionExpressions(
                                Collections.singletonMap(
                                        topic, new FilterExpression("*", FilterExpressionType.TAG)))
                        .setMessageListener(
                                view -> {
                                    String body =
                                            StandardCharsets.UTF_8
                                                    .decode(view.getBody())
                                                    .toString();
                                    try {
                                        long orderId = extractLong(body, "orderId");
                                        if (orderId <= 0)
                                            throw new IllegalArgumentException("非法订单号");
                                        // 迟到、重复、已支付的消息都会安全跳过；异常才让 MQ 重试。
                                        boolean closed = closeOrderUseCase.expire(orderId);
                                        log.info("购物超时消息处理 orderId={} closed={}", orderId, closed);
                                        return ConsumeResult.SUCCESS;
                                    } catch (IllegalArgumentException poison) {
                                        log.error("丢弃非法超时消息 body={}", body, poison);
                                        return ConsumeResult.SUCCESS;
                                    } catch (RuntimeException e) {
                                        // 只有系统异常才交给 MQ 重试
                                        log.error("超时消息处理异常，交由 MQ 重试 body={}", body, e);
                                        return ConsumeResult.FAILURE;
                                    }
                                })
                        .build();
        log.info("超时消息消费者已启动 topic={} group={}", topic, group);
    }

    @PreDestroy
    public void stop() throws Exception {
        if (consumer != null) {
            consumer.close();
        }
    }

    /** 按真实 JSON 结构读取订单号，避免用字符串截取误接收破损消息。 Jackson 已随工程引入；订单号可以是整数字段或无精度损失的数字字符串。 */
    static long extractLong(String json, String field) {
        try {
            var root = new com.fasterxml.jackson.databind.ObjectMapper().readTree(json);
            if (root == null || !root.isObject())
                throw new IllegalArgumentException("消息必须为 JSON 对象");
            var node = root.get(field);
            if (node == null || (!node.isIntegralNumber() && !node.isTextual()))
                throw new IllegalArgumentException("消息缺少整数字段 " + field);
            // 同时支持数值和字符串 ID，拒绝小数、溢出和空值。
            return Long.parseLong(node.asText());
        } catch (com.fasterxml.jackson.core.JsonProcessingException ex) {
            throw new IllegalArgumentException("消息不是合法 JSON", ex);
        }
    }
}
