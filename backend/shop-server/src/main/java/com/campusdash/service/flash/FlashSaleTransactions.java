package com.campusdash.service.flash;

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.flash.*;
import com.campusdash.dto.flash.FlashPublishRequest;
import com.campusdash.mapper.commerce.*;
import com.campusdash.mapper.flash.*;
import com.campusdash.integration.messaging.OrderTimeoutMessages;

import org.springframework.beans.factory.annotation.*;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Instant;
import java.util.*;

/** 所有 MySQL 事务在独立 Bean 上，由门面调用，避免同类调用使事务失效。 */
@Service
public class FlashSaleTransactions {
    @Autowired private FlashActivityMapper activities;
    @Autowired private FlashRequestMapper requests;
    @Autowired private FlashPurchaseMapper purchases;
    @Autowired private FlashRedisService redis;
    @Autowired private CatalogMapper catalog;
    @Autowired private CheckoutMapper clock;
    @Autowired private OrderMapper orders;
    @Autowired private OrderItemMapper items;
    @Autowired private OrderEventMapper events;
    @Autowired private OrderTimeoutMessages timeouts;
    @Autowired private SnowflakeIdGenerator ids;

    @Value("${shop.payment-timeout-seconds:900}")
    private long paymentSeconds;

    /** 首次消费时登记申请。主键和买家幂等键唯一约束防止并发重复插入。 */
    @Transactional(rollbackFor = Exception.class)
    public void register(FlashRequest r) {
        r.setUpdatedAt(Instant.ofEpochMilli(clock.now()));
        try {
            requests.insert(r);
        } catch (DuplicateKeyException duplicate) {
            // 另一消费者已保存同一个申请，后续仍调用 fulfill，由状态和行锁判断是否下单。
            // 不同申请占用了唯一键时不能当成成功，保留异常便于定位。
            if (requests.selectById(r.getId()) == null) throw duplicate;
        }
    }

    @Transactional(rollbackFor = Exception.class)
    public void fail(long id, String code) {
        var r = requests.lock(id);
        if (r == null || !r.getStatus().equals("QUEUED")) return;
        requests.update(
                null,
                Wrappers.<FlashRequest>lambdaUpdate()
                        .eq(FlashRequest::getId, id)
                        .set(FlashRequest::getStatus, "FAILED")
                        .set(FlashRequest::getFailureCode, code));
    }

    @Transactional(rollbackFor = Exception.class)
    public boolean fulfill(long id) {
        var r = requests.lock(id);
        if (r == null) throw new IllegalStateException("抢购消息缺少持久化申请，等待重试");
        if (!r.getStatus().equals("QUEUED")) return false;
        // 先普通读取活动信息，同场的其他买家可以并行准备订单。
        var a = activities.selectById(r.getActivityId());
        if (a == null || !(a.getStatus().equals("OPEN") || a.getStatus().equals("PREPARING"))
                || a.getRemaining() <= 0)
            throw new CommerceException("FLASH_SOLD_OUT", "活动库存不足");
        if (purchases.selectCount(
                        Wrappers.<FlashPurchase>lambdaQuery()
                                .eq(FlashPurchase::getActivityId, a.getId())
                                .eq(FlashPurchase::getBuyerId, r.getBuyerId()))
                > 0) throw new CommerceException("FLASH_BUYER_LIMIT", "每人每场活动限购一件");
        var p =
                catalog.find(a.getSkuId())
                        .orElseThrow(() -> new CommerceException("PRODUCT_UNAVAILABLE", "活动商品已下架"));
        long now = clock.now(), orderId = ids.nextId();
        var line =
                new Line(
                        p.productId(),
                        p.skuId(),
                        p.title(),
                        p.specification(),
                        a.getPriceCents(),
                        1);
        var order =
                new Order(
                        orderId,
                        r.getBuyerId(),
                        "PENDING_PAYMENT",
                        r.getAddress(),
                        List.of(line),
                        a.getPriceCents(),
                        now,
                        now + paymentSeconds * 1000,
                        null,
                        "");
        orders.insert(order);
        items.insert(
                new OrderItemRow(
                        orderId,
                        line.skuId(),
                        line.productId(),
                        line.title(),
                        line.specification(),
                        line.priceCents(),
                        1));
        events.insert(new OrderEventRow(null, orderId, "", "PENDING_PAYMENT", "FLASH_SALE", null));
        var purchase = new FlashPurchase();
        purchase.setActivityId(a.getId());
        purchase.setBuyerId(r.getBuyerId());
        purchase.setRequestId(id);
        purchase.setOrderId(orderId);
        purchases.insert(purchase);
        // 申请行从事务开始就由本次消费持锁；这里写的成功状态在提交后才可见。
        requests.update(
                null,
                Wrappers.<FlashRequest>lambdaUpdate()
                        .eq(FlashRequest::getId, id)
                        .set(FlashRequest::getStatus, "SUCCESS")
                        .set(FlashRequest::getOrderId, orderId));

        // 到扣库存才锁活动行。预热已成功、尚待写入 OPEN 的活动也能兑现已受理的申请。
        // 这是提交前最后一条 SQL。更新零行时，申请状态和本次写入的订单一起回滚。
        if (activities.update(
                        null,
                        Wrappers.<FlashActivity>lambdaUpdate()
                                .eq(FlashActivity::getId, a.getId())
                                .in(FlashActivity::getStatus, "OPEN", "PREPARING")
                                .ge(FlashActivity::getRemaining, 1)
                                .setDecrBy(FlashActivity::getRemaining, 1))
                != 1) throw new CommerceException("FLASH_SOLD_OUT", "活动库存不足");
        timeouts.sendAfterCommit(orderId, order.expiresAt());
        return true;
    }

    @Transactional(rollbackFor = Exception.class)
    public void createAndAllocate(long id, FlashPublishRequest body) {
        if (id <= 0 || body == null) throw new CommerceException("INVALID_REQUEST", "活动 ID 或参数不合法");
        body.validate();
        if (!body.endsAt().isAfter(Instant.ofEpochMilli(clock.now())))
            throw new CommerceException("ACTIVITY_ENDED", "活动已结束");
        activities.insert(body.newActivity(id));
        allocateStock(body.skuId(), body.stockTotal());
    }

    private void allocateStock(String skuId, int quantity) {
        int allocated = catalog.update(null, Wrappers.<Sku>lambdaUpdate()
                .eq(Sku::getId, skuId).eq(Sku::isActive, true)
                .ge(Sku::getAvailable, quantity)
                .setDecrBy(Sku::getAvailable, quantity)
                .setIncrBy(Sku::getReserved, quantity)
                .setIncrBy(Sku::getVersion, 1));
        if (allocated != 1)
            throw new CommerceException("ALLOCATION_FAILED", "SKU 不可用或可售库存不足");
    }

    /** 为已有活动继续发布。旧版本保存的草稿可在这里完成第一次划拨。 */
    @Transactional(rollbackFor = Exception.class)
    public void resumePublication(long id, FlashPublishRequest body) {
        var a = activities.lock(id);
        if (a == null || !body.equals(FlashPublishRequest.from(a)))
            throw new CommerceException("REQUEST_CONFLICT", "该活动 ID 已用于其他发布参数");
        if (a.getStatus().equals("CLOSED") || !a.getEndsAt().isAfter(Instant.ofEpochMilli(clock.now())))
            throw new CommerceException("ACTIVITY_ENDED", "活动已结束");
        if (a.getStatus().equals("DRAFT")) {
            allocateStock(a.getSkuId(), a.getStockTotal());
            activities.update(null, Wrappers.<FlashActivity>lambdaUpdate()
                    .eq(FlashActivity::getId, id).set(FlashActivity::getStatus, "PREPARING"));
        }
    }

    /** 划拨事务已经提交；预热失败时保留 PREPARING，重试不会重复划拨。 */
    @Transactional(rollbackFor = Exception.class)
    public void prepare(long id) {
        var a = activities.lock(id);
        if (!"PREPARING".equals(a.getStatus()) || a.getEndsAt().toEpochMilli() <= clock.now()) return;

        redis.initialize(a);
        activities.update(null, Wrappers.<FlashActivity>lambdaUpdate()
                .eq(FlashActivity::getId, id).set(FlashActivity::getStatus, "OPEN"));
    }

    @Transactional(rollbackFor = Exception.class)
    public void closeEnded(long id) {
        var a = activities.lock(id);
        if ("CLOSED".equals(a.getStatus()) || a.getEndsAt().toEpochMilli() > clock.now()) return;
        redis.expireActivityAt(id, a.getEndsAt());
        if (redis.hasPending(id)) return;
        if (requests.selectCount(
                        Wrappers.<FlashRequest>lambdaQuery()
                                .eq(FlashRequest::getActivityId, id)
                                .eq(FlashRequest::getStatus, "QUEUED"))
                > 0) return;
        if (a.getRemaining() > 0 && catalog.releaseStock(a.getSkuId(), a.getRemaining()) != 1)
            throw new IllegalStateException("活动划拨库存不一致");
        activities.update(
                null,
                Wrappers.<FlashActivity>lambdaUpdate()
                        .eq(FlashActivity::getId, id)
                        .set(FlashActivity::getStatus, "CLOSED")
                        .set(FlashActivity::getReleased, a.getReleased() + a.getRemaining())
                        .set(FlashActivity::getRemaining, 0));
    }
}
