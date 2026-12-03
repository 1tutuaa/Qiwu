package com.campusdash.service.flash;

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.flash.*;
import com.campusdash.dto.flash.FlashPublishRequest;
import com.campusdash.mapper.flash.*;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.time.Instant;
import java.util.*;

/** Lua 原子预扣并登记发件箱，RocketMQ 建单消费者驱动本地数据库事务。 */
@Service
public class FlashSaleService {
    private static final Logger log = LoggerFactory.getLogger(FlashSaleService.class);

    @Autowired private FlashSaleTransactions tx;
    @Autowired private FlashRedisService redis;
    @Autowired private FlashRequestMapper requests;
    @Autowired private FlashActivityMapper activities;

    @Value("${shop.flash.publisher-user-id:0}")
    private long publisherUserId;

    public FlashActivity publish(long user, long id, FlashPublishRequest body) {
        requirePublisher(user);
        return publishActivity(id, body);
    }

    private void requirePublisher(long user) {
        if (publisherUserId <= 0 || user != publisherUserId)
            throw new CommerceException("FORBIDDEN", "需要活动管理权限");
    }

    public FlashRedisService.FailurePage failures(long user, long activity, boolean dead, String cursor, int limit) {
        requirePublisher(user);
        return redis.failures(activity, dead, cursor, limit);
    }

    public boolean review(long user, long activity, String deadId, FlashRedisService.Action action) {
        requirePublisher(user);
        return redis.review(activity, deadId, action);
    }

    /** 手动发布和启动时的演示活动共享同一条创建、预热流程。 */
    public FlashActivity publishActivity(long id, FlashPublishRequest body) {
        try {
            tx.createAndAllocate(id, body);
        } catch (org.springframework.dao.DuplicateKeyException existingId) {
            tx.resumePublication(id, body);
        }
        try {
            tx.prepare(id);
            var a = activities.selectById(id);
            if (a.getStatus().equals("OPEN") && redis.exists(id)) return a;
        } catch (org.springframework.data.redis.RedisConnectionFailureException
                | org.springframework.dao.QueryTimeoutException unavailable) {
            log.warn("发布预热待重试 activityId={}", id, unavailable);
        }
        throw new CommerceException("FLASH_NOT_READY", "活动已创建，稍后用原活动 ID 和参数重试发布");
    }

    public List<FlashActivity> activities() {
        return activities.selectList(
                Wrappers.<FlashActivity>lambdaQuery()
                        .in(FlashActivity::getStatus, "OPEN", "CLOSED")
                        .orderByDesc(FlashActivity::getId)
                        .last("LIMIT 50"));
    }

    @Autowired private com.campusdash.common.SnowflakeIdGenerator ids;

    /** 缓存优先；回执过期/Redis 不可用时可查数据库，始终校验归属。 */
    public FlashRequest result(long buyer, long id) {
        try {
            var cached = redis.ticket(id);
            if (cached != null) {
                if (cached.getBuyerId() != buyer)
                    throw new CommerceException("REQUEST_NOT_FOUND", "请求不存在");
                return cached;
            }
        } catch (org.springframework.dao.DataAccessException unavailable) {
            // 查询可以降级；抢购提交不允许绕过 Redis 去数据库争抢。
        }
        var r =
                requests.selectOne(
                        Wrappers.<FlashRequest>lambdaQuery()
                                .eq(FlashRequest::getId, id)
                                .eq(FlashRequest::getBuyerId, buyer));
        if (r == null) throw new CommerceException("REQUEST_NOT_FOUND", "请求不存在");
        return r;
    }

    /** 入口不访问数据库：Lua 预扣、保存申请并写入 ZSet 发件箱。 */
    public FlashRequest submit(long buyer, long activity, String key, String address) {
        if (key == null
                || !key.matches("[A-Za-z0-9_-]{8,80}")
                || address == null
                || address.isBlank()
                || address.strip().length() > 240)
            throw new CommerceException("INVALID_REQUEST", "请求号或地址不合法");
        var r = new FlashRequest();
        r.setId(ids.nextId());
        r.setBuyerId(buyer);
        r.setActivityId(activity);
        r.setRequestKey(key);
        r.setAddress(address.strip());
        r.setStatus("QUEUED");
        r.setFailureCode("");
        r.setCreatedAt(java.time.Instant.now());
        r.setUpdatedAt(r.getCreatedAt());
        try {
            return redis.submit(r);
        } catch (org.springframework.dao.DataAccessException unavailable) {
            throw new CommerceException("RESULT_UNKNOWN", "申请结果待确认，请保留原申请号稍后重试");
        }
    }

    /** 由 MQ 建单消费者调用。事务和回执均完成后清除该轮次的在途标记。 */
    public void consume(long activity, FlashRedisService.Delivery delivery) {
        if (!redis.outstanding(activity, delivery)) return; // 已完成或已由人工处理的旧轮次。
        if (delivery.action() == FlashRedisService.Action.REJECT) {
            ensureRegistered(delivery.requestId());
            // 已提交的成功订单受申请行锁与状态保护；此时只补回执。
            tx.fail(delivery.requestId(), "MANUAL_REJECTED");
            publishResult(delivery.requestId());
        } else {
            process(delivery.requestId());
        }
        redis.completed(activity, delivery);
    }

    private void ensureRegistered(long id) {
        if (requests.selectById(id) != null) return;
        var ticket = redis.ticket(id);
        if (ticket == null) throw new IllegalStateException("缺少抢购申请回执");
        tx.register(ticket);
    }

    public boolean process(long id) {
        ensureRegistered(id);
        boolean created;
        try {
            created = tx.fulfill(id);
        } catch (CommerceException rejected) {
            tx.fail(id, rejected.code());
            created = false;
        }
        // 重投消息看到 FAILED 也要继续补偿。释放失败时异常向外传播，申请号保留在 ZSet，MQ 重投后继续。
        publishResult(id);
        return created;
    }

    private void publishResult(long id) {
        var r = requests.selectById(id);
        if (r == null) throw new IllegalStateException("申请记录不存在");
        finishResult(r);
    }

    private void finishResult(FlashRequest r) {
        if (r.getStatus().equals("SUCCESS")) redis.finish(r);
        else if (r.getStatus().equals("FAILED")) {
            r.setCompensated(true);
            redis.finish(r); // 回执发布和按所有权释放在同一个 Lua 中完成
            requests.update(
                    null,
                    Wrappers.<FlashRequest>lambdaUpdate()
                            .eq(FlashRequest::getId, r.getId())
                            .eq(FlashRequest::getStatus, "FAILED")
                            .eq(FlashRequest::getCompensated, false)
                            .set(FlashRequest::getCompensated, true));
        } else {
            throw new IllegalStateException("申请尚未到达终态 " + r.getId());
        }
    }

    /** Worker 每轮逐场检查待办，按活动状态决定是否需要预热或关场。 */
    public void maintainActivities() {
        var activeActivities = activities.selectList(Wrappers.<FlashActivity>lambdaQuery()
                .in(FlashActivity::getStatus, "PREPARING", "OPEN"));

        for (var activity : activeActivities) {
            long id = activity.getId();
            try {
                redis.migrateLegacyPending(id);

                if (!activity.getEndsAt().isAfter(Instant.now())) {
                    tx.closeEnded(id);
                } else if ("PREPARING".equals(activity.getStatus())) {
                    tx.prepare(id);
                }
            } catch (RuntimeException failure) {
                log.error("活动维护失败 activityId={}", id, failure);
            }
        }
    }

    /** 安静窗口下核对 Redis 余量 = DB 未转单余量 - 已持有但未转单的名额；不自动覆盖库存。 */
    public Map<String, Object> audit(long id) {
        var a = activities.selectById(id);
        if (a == null) throw new CommerceException("ACTIVITY_NOT_FOUND", "活动不存在");
        if (a.getStatus().equals("CLOSED"))
            return Map.of(
                    "activityId",
                    "" + id,
                    "stable",
                    true,
                    "consistent",
                    a.getRemaining() == 0,
                    "status",
                    "CLOSED");
        var snapshot = redis.snapshot(id);
        // 截止时 Hash 自然过期，等待已受理申请完成后才能核对最终库存。
        if (snapshot.isEmpty() && !a.getEndsAt().isAfter(java.time.Instant.now()))
            return Map.of("activityId", "" + id, "stable", false, "consistent", false,
                    "reason", "AWAITING_CLOSE");
        if (snapshot.isEmpty())
            return Map.of(
                    "activityId",
                    "" + id,
                    "stable",
                    true,
                    "consistent",
                    false,
                    "reason",
                    "CACHE_MISSING");
        int pending = 0, invalid = 0;
        boolean stable = true;
        long recent = System.currentTimeMillis() - 2000;
        for (var entry : snapshot.entrySet())
            if (entry.getKey().toString().startsWith("b:")) {
                long requestId = Long.parseLong(entry.getValue().toString());
                var r = requests.selectById(requestId);
                if (r == null) r = redis.ticket(requestId);
                if (r == null
                        || r.getActivityId() != id
                        || !entry.getKey().toString().equals("b:" + r.getBuyerId())
                        || r.getStatus().equals("FAILED")) invalid++;
                else {
                    if (!r.getStatus().equals("SUCCESS")) pending++;
                    if (r.getUpdatedAt().toEpochMilli() > recent) stable = false;
                }
            }
        var after = activities.selectById(id);
        stable =
                stable
                        && after.getRemaining() == a.getRemaining()
                        && snapshot.equals(redis.snapshot(id));
        int stock = Integer.parseInt(snapshot.get("stock").toString());
        return Map.of(
                "activityId",
                "" + id,
                "stable",
                stable,
                "consistent",
                stable && invalid == 0 && stock == a.getRemaining() - pending,
                "databaseRemaining",
                a.getRemaining(),
                "redisAvailable",
                stock,
                "pendingHolds",
                pending,
                "invalidHolds",
                invalid);
    }
}
