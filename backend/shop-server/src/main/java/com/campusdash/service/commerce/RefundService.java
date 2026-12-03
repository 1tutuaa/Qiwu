package com.campusdash.service.commerce;

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.common.*;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.wallet.*;
import com.campusdash.mapper.commerce.*;
import com.campusdash.mapper.wallet.*;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 演示钱包的整单退款：退款、流水和库存必须原子提交，不包含外部支付渠道或物流退货。 */
@Service
public class RefundService {
    @Autowired private OrderMapper orders;
    @Autowired private WalletMapper wallets;
    @Autowired private LedgerMapper ledgers;
    @Autowired private CatalogMapper catalog;
    @Autowired private OrderItemMapper orderItems;
    @Autowired private OrderEventMapper events;
    @Autowired private SnowflakeIdGenerator ids;

    @Transactional(rollbackFor = Exception.class)
    public Order refund(long buyer, long id) {
        Order order =
                orders.lock(id)
                        .orElseThrow(() -> new CommerceException("ORDER_NOT_FOUND", "订单不存在"));
        if (order.buyerId() != buyer) throw new CommerceException("ORDER_NOT_FOUND", "订单不存在");
        if (order.status().equals("REFUNDED")) return order;
        if (!order.status().equals("PAID"))
            throw new CommerceException("ORDER_NOT_REFUNDABLE", "仅已付款订单可以退款");
        var user = wallets.findByOwner(buyer, AccountType.USER).orElseThrow();
        //表：商户钱包表
        var merchant = wallets.findByOwner(-3, AccountType.MERCHANT).orElseThrow();
        wallets.lockForTransfer(user.id(), merchant.id());
        Money amount = Money.ofCents(order.totalCents());
        if (wallets.casDebit(merchant.id(), amount) != 1)
            throw new CommerceException("MERCHANT_BALANCE_INSUFFICIENT", "商户余额不足，退款未完成，请稍后重试");
        if (wallets.casCredit(user.id(), amount) != 1) throw new IllegalStateException("买家钱包不存在");
        String biz = "shop-refund:" + id;
        //表：资金流水
        ledgers.insertLedger(
                new LedgerEntry(
                        ids.nextId(),
                        biz,
                        merchant.id(),
                        -3,
                        LedgerEntry.Direction.DEBIT,
                        amount,
                        wallets.findById(merchant.id()).orElseThrow().available(),
                        LedgerEntry.RefType.COMMERCE_REFUND,
                        id));
        ledgers.insertLedger(
                new LedgerEntry(
                        ids.nextId(),
                        biz,
                        user.id(),
                        buyer,
                        LedgerEntry.Direction.CREDIT,
                        amount,
                        wallets.findById(user.id()).orElseThrow().available(),
                        LedgerEntry.RefType.COMMERCE_REFUND,
                        id));
        //退款了，把库存还原一下
        for (Line line : order.items()) {
            int changed =
                    //	表：商品库存
                    catalog.update(
                            null,
                            Wrappers.<Sku>lambdaUpdate()
                                    .eq(Sku::getId, line.skuId())
                                    .ge(Sku::getSold, line.quantity())
                                    .setDecrBy(Sku::getSold, line.quantity())
                                    .setIncrBy(Sku::getAvailable, line.quantity())
                                    .setIncrBy(Sku::getVersion, 1));
            if (changed != 1) throw new IllegalStateException("已售库存不一致，退款回滚");
        }
        //表：订单主表
        if (orders.update(
                        null,
                        Wrappers.<Order>update()
                                .eq("id", id)
                                .eq("status", "PAID")
                                .set("status", "REFUNDED")
                                .set("close_reason", "BUYER_REFUND")
                                .setSql("version=version+1"))
                != 1) throw new IllegalStateException("退款订单状态冲突");
        // 订单明细中的预占状态跟随整单退款。
        orderItems.changeReservationStatus(order, "COMMITTED", "REFUNDED");
        //表：订单操作轨迹
        events.insert(new OrderEventRow(null, id, "PAID", "REFUNDED", "BALANCE_REFUND", null));
        return orders.find(id, buyer).orElseThrow();
    }
}
