package com.campusdash.service.flash;

import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.flash.*;
import com.fasterxml.jackson.databind.*;

import org.springframework.beans.factory.annotation.*;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.*;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Service;

import java.time.*;
import java.util.*;

/** 抢购热入口只访问 Redis；所有脚本键共用同一 hash tag。 */
@Service
public class FlashRedisService {
    @Value("${shop.flash.redis-prefix:shop:flash:{flash}:}")
    private String prefix;

    public String prefix() {
        return prefix;
    }

    @Autowired private StringRedisTemplate redis;

    @Value("${shop.flash.receipt-ttl-seconds:86400}")
    private long receiptTtl;

    @Value("${shop.flash.outbox-lease-ms:${shop.flash.stream-claim-idle-ms:60000}}")
    private long leaseMs;

    @Value("${shop.flash.outbox-retry-base-ms:1000}")
    private long retryBaseMs;

    @jakarta.annotation.PostConstruct
    void validateWindow() {
        if (leaseMs <= 0 || retryBaseMs <= 0) throw new IllegalArgumentException("发件箱时间间隔必须为正数");
    }

    private static final ObjectMapper JSON =
            new ObjectMapper()
                    .findAndRegisterModules()
                    .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

    private static <T> DefaultRedisScript<T> script(String file, Class<T> type) {
        var s = new DefaultRedisScript<T>();
        s.setLocation(new ClassPathResource("lua/" + file));
        s.setResultType(type);
        return s;
    }

    private static final DefaultRedisScript<String> ADMIT = script("flash-admit.lua", String.class);
    private static final DefaultRedisScript<Long> FINISH = script("flash-finish.lua", Long.class),
            INIT = script("flash-init.lua", Long.class);

    public String key(long activity) {
        return prefix + "activity:" + activity;
    }

    public String ticketKey(long id) {
        return prefix + "request:" + id;
    }

    public String idemKey(long buyer, String key) {
        return prefix + "idem:" + buyer + ":" + key;
    }

    public String outboxKey(long activity) {
        return prefix + "outbox:" + activity;
    }

    private String readyKey() {
        return prefix + "outbox:ready";
    }

    public FlashRequest submit(FlashRequest request) {
        var result =
                redis.execute(
                        ADMIT,
                        List.of(
                                key(request.getActivityId()),
                                idemKey(request.getBuyerId(), request.getRequestKey()),
                                ticketKey(request.getId()),
                                outboxKey(request.getActivityId()), readyKey()),
                        encode(request),
                        "" + Math.max(60, receiptTtl));
        if (result == null) throw new IllegalStateException("Redis 无回执");
        return decode(result);
    }

    public FlashRequest ticket(long id) {
        var raw = redis.opsForValue().get(ticketKey(id));
        return raw == null ? null : decode(raw);
    }

    public boolean exists(long id) {
        return Boolean.TRUE.equals(redis.hasKey(key(id)));
    }

    public Map<Object, Object> snapshot(long id) {
        return redis.opsForHash().entries(key(id));
    }

    public boolean hasPending(long activity) {
        // 同时检查新旧待办，防止关场与升级迁移并发。
        return redis.execute(HAS_PENDING, List.of(prefix + "pending:" + activity,
                outboxKey(activity), deadKey(activity), flightKey(activity), legacyStreamKey(activity))) == 1L;
    }

    private String roundKey(long activity) { return prefix + "outbox:round:" + activity; }
    private String legacyStreamKey(long activity) { return prefix + "stream:orders:" + activity; }
    private String flightKey(long activity) { return prefix + "mq:inflight:" + activity; }
    private String deadKey(long activity) { return prefix + "stream:dead:" + activity; }
    private String failureKey(long activity) { return prefix + "stream:failures:" + activity; }

    private static final DefaultRedisScript<Long> HAS_PENDING = new DefaultRedisScript<>(
            "return (redis.call('EXISTS', KEYS[1]) + redis.call('ZCARD', KEYS[2]) + redis.call('XLEN', KEYS[3]) + redis.call('HLEN', KEYS[4]) + redis.call('XLEN', KEYS[5]) > 0) and 1 or 0",
            Long.class);
    private static final DefaultRedisScript<List> FAILURES = script("flash-stream-failures.lua", List.class);
    private static final DefaultRedisScript<Long> REVIEW = script("flash-stream-review.lua", Long.class);
    private static final DefaultRedisScript<List> READ = script("flash-outbox-claim.lua", List.class);
    private static final DefaultRedisScript<Long> DELIVERY = script("flash-mq-delivery.lua", Long.class);
    private static final DefaultRedisScript<Long> MIGRATE = script("flash-outbox-migrate.lua", Long.class);

    public enum Action { RETRY, REJECT }

    public record Delivery(String entryId, long requestId, Action action) {
        public Delivery(String entryId, long requestId) { this(entryId, requestId, Action.RETRY); }
    }
    public record FailureDetail(String requestId, String sourceId, Action action, String category,
                                String reason, long deliveries, int failures, long failedAt) {}
    public record FailureEntry(String id, FailureDetail detail) {}
    public record FailurePage(String nextCursor, List<FailureEntry> entries) {}
    public record Claim(Delivery delivery, String leaseToken) {}

    public Set<String> readyActivities() {
        return Objects.requireNonNull(redis.opsForSet().members(readyKey()));
    }

    public List<Claim> claimBatch(long activity) {
        String token = UUID.randomUUID().toString();
        List<?> raw = Objects.requireNonNull(redis.execute(READ, List.of(outboxKey(activity), roundKey(activity)),
                Long.toString(leaseMs), token));
        var claims = new ArrayList<Claim>();
        for (int i = 0; i < raw.size(); i += 3) {
            var delivery = new Delivery((String) raw.get(i), Long.parseLong((String) raw.get(i + 1)),
                    Action.valueOf((String) raw.get(i + 2)));
            claims.add(new Claim(delivery, token));
        }
        return claims;
    }

    private boolean deliveryState(String operation, long activity, Delivery delivery, String detail) {
        return deliveryState(operation, activity, delivery, detail, "");
    }

    private boolean deliveryState(String operation, long activity, Delivery delivery, String detail, String lease) {
        return redis.execute(DELIVERY, List.of(outboxKey(activity), readyKey(), failureKey(activity),
                        deadKey(activity), roundKey(activity), flightKey(activity), legacyStreamKey(activity)),
                operation, Long.toString(activity), delivery.entryId(), Long.toString(delivery.requestId()),
                delivery.action().name(), detail, lease, Long.toString(retryBaseMs)) == 1L;
    }

    public void forwarded(long activity, Delivery delivery) { deliveryState("sent", activity, delivery, ""); }
    public boolean outstanding(long activity, Delivery delivery) { return deliveryState("active", activity, delivery, ""); }
    public void completed(long activity, Delivery delivery) { deliveryState("done", activity, delivery, ""); }

    public void forwardingFailed(long activity, Claim claim) {
        deliveryState("send-failed", activity, claim.delivery(),
                failureJson(claim.delivery(), 0, "BROKER_SEND", "未确认 Broker 接收"), claim.leaseToken());
    }

    /** 不可解析的外部消息没有可验证的活动或申请号，按 Broker 消息 ID 单独登记。 */
    public void recordUnreadable(String messageId) {
        var detail = new FailureDetail("", messageId, null, "INVALID_MESSAGE",
                "死信报文缺少合法的申请标识，请按消息 ID 在 Broker 核查", 0, 0, System.currentTimeMillis());
        try {
            redis.opsForHash().putIfAbsent(failureKey(0), messageId, JSON.writeValueAsString(detail));
        } catch (com.fasterxml.jackson.core.JsonProcessingException failure) {
            throw new IllegalStateException("无法登记无效消息", failure);
        }
    }

    public void noteFailure(long activity, Delivery delivery, int attempts, String category, String reason) {
        deliveryState("failed", activity, delivery, failureJson(delivery, attempts, category, reason));
    }

    public void receiveDeadLetter(long activity, Delivery delivery, int attempts) {
        deliveryState("review", activity, delivery, failureJson(delivery, attempts, "MQ_DLQ", "Broker 已转入死信队列"));
    }

    private String failureJson(Delivery delivery, int attempts, String category, String reason) {
        try {
            return JSON.writeValueAsString(new FailureDetail(Long.toString(delivery.requestId()), delivery.entryId(),
                    delivery.action(), category, reason, attempts, attempts, System.currentTimeMillis()));
        } catch (com.fasterxml.jackson.core.JsonProcessingException failure) {
            throw new IllegalStateException("无法序列化待核查记录", failure);
        }
    }

    public FailurePage failures(long activity, boolean dead, String cursor, int limit) {
        String pattern = dead ? "(0|[0-9]{1,20}-[0-9]{1,20})" : "[0-9]{1,20}";
        if (!cursor.matches(pattern) || limit < 1 || limit > 100)
            throw new CommerceException("INVALID_REQUEST", "游标或分页大小不合法");
        List<?> rows = Objects.requireNonNull(redis.execute(FAILURES, List.of(deadKey(activity), failureKey(activity)),
                dead ? "dead" : "pending", cursor, Integer.toString(limit)));
        var entries = new ArrayList<FailureEntry>();
        for (int i = 1; i < rows.size(); i += 2) {
            try {
                entries.add(new FailureEntry((String) rows.get(i), JSON.readValue((String) rows.get(i + 1), FailureDetail.class)));
            } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
                throw new IllegalStateException("失败记录格式异常", e);
            }
        }
        return new FailurePage((String) rows.getFirst(), entries);
    }

    public boolean review(long activity, String deadId, Action action) {
        if (!deadId.matches("[0-9]{1,20}-[0-9]{1,20}"))
            throw new CommerceException("INVALID_REQUEST", "死信编号不合法");
        return redis.execute(REVIEW, List.of(deadKey(activity), outboxKey(activity), readyKey(), roundKey(activity)), deadId,
                 Long.toString(activity), action.name()) == 1L;
    }

    public void migrateLegacyPending(long activity) {
        redis.execute(MIGRATE, List.of(outboxKey(activity), roundKey(activity), readyKey(),
                flightKey(activity), legacyStreamKey(activity), prefix + "stream:ready",
                prefix + "pending:" + activity, prefix + "retry-delay:" + activity), Long.toString(activity));
    }

    /** 只能发布数据库已确定的终态。成功保留限购，失败按所有权归还。 */
    public void finish(FlashRequest request) {
        if (!Set.of("SUCCESS", "FAILED").contains(request.getStatus()))
            throw new IllegalArgumentException("回执不是终态");
        redis.execute(
                FINISH,
                List.of(
                        key(request.getActivityId()),
                        ticketKey(request.getId()),
                        idemKey(request.getBuyerId(), request.getRequestKey())),
                encode(request),
                "" + Math.max(60, receiptTtl));
    }

    public void initialize(FlashActivity activity) {
        redis.execute(INIT, List.of(key(activity.getId())),
                String.valueOf(activity.getRemaining()),
                String.valueOf(activity.getStartsAt().toEpochMilli()),
                String.valueOf(activity.getEndsAt().toEpochMilli()));
    }

    public void expireActivityAt(long activity, Instant endsAt) {
        redis.expireAt(key(activity), endsAt);
    }

    public String encode(FlashRequest r) {
        var m = new LinkedHashMap<String, Object>();
        m.put("id", "" + r.getId());
        m.put("activityId", "" + r.getActivityId());
        m.put("buyerId", "" + r.getBuyerId());
        m.put("requestKey", r.getRequestKey());
        m.put("address", r.getAddress());
        m.put("status", r.getStatus());
        m.put("orderId", r.getOrderId() == null ? null : "" + r.getOrderId());
        m.put("failureCode", r.getFailureCode());
        m.put("compensated", r.getCompensated());
        m.put("createdAt", r.getCreatedAt());
        m.put("updatedAt", r.getUpdatedAt());
        try {
            return JSON.writeValueAsString(m);
        } catch (Exception e) {
            throw new IllegalArgumentException("申请回执序列化失败", e);
        }
    }

    public FlashRequest decode(String raw) {
        try {
            var node = JSON.readTree(raw);
            if ("FLASH_NOT_READY".equals(node.path("error").asText()))
                throw new CommerceException("FLASH_NOT_READY", "活动尚未就绪，请保留原申请号稍后重试");
            if (node.has("error"))
                throw new CommerceException(node.get("error").asText(), "同一请求号的活动或地址不一致");
            var request = JSON.treeToValue(node, FlashRequest.class);
            // 旧版缓存可能仍保存已恢复排队的申请，终态回执会在消费后覆盖它。
            if ("NEEDS_REVIEW".equals(request.getStatus())) {
                request.setStatus("QUEUED");
                request.setFailureCode("");
            }
            return request;
        } catch (CommerceException e) {
            throw e;
        } catch (Exception e) {
            throw new IllegalArgumentException("申请回执无法解析", e);
        }
    }
}
