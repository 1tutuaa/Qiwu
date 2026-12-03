package com.campusdash.service.commerce;

import static com.campusdash.service.commerce.QuoteService.fail;

import com.campusdash.common.BizException;
import com.campusdash.common.ErrorCode;
import com.campusdash.common.Money;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Line;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.wallet.LedgerEntry;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.mapper.wallet.WalletMapper;
import com.campusdash.mapper.wallet.LedgerMapper;
import com.campusdash.mapper.commerce.OrderItemMapper;
import com.campusdash.mapper.commerce.OrderEventMapper;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 演示余额支付。使用钱包条件更新与双边流水；付款由用户按钮触发，模型没有支付工具。 */
@Service
public class PaymentService {

    @Autowired private OrderMapper orders;

    @Autowired private CatalogMapper catalog;

    @Autowired private WalletMapper wallets;
    @Autowired private LedgerMapper ledgers;
    @Autowired private OrderItemMapper orderItems;
    @Autowired private OrderEventMapper events;

    @Autowired private SnowflakeIdGenerator ids;

    @Transactional(rollbackFor = Exception.class)
    public Order pay(long buyer, long id) {
        Order o =
                orders.lock(id)//锁单，加数据库行锁
                        .orElseThrow(() -> new CommerceException("ORDER_NOT_FOUND", "订单不存在"));
        if (o.buyerId() != buyer) fail("ORDER_NOT_FOUND", "订单不存在");
        // 同订单重复支付直接返回成功，不再动余额。
        if (o.status().equals("PAID")) return o;
        if (!orders.markPaid(id)) fail("ORDER_NOT_PAYABLE", "订单已关闭或已超时，不能付款");
        var payer =
                //买家的钱包账户
                wallets.findByOwner(buyer, AccountType.USER)
                        .orElseThrow(() -> new BizException(ErrorCode.ACCOUNT_NOT_FOUND));
        var merchant =
                //项目中约定的商户钱包
                wallets.findByOwner(-3, AccountType.MERCHANT)
                        .orElseThrow(() -> new BizException(ErrorCode.ACCOUNT_NOT_FOUND));
        wallets.lockForTransfer(payer.id(),merchant.id());
       //订单总金额，从数据库订单读取，单位是分。
        Money amount = Money.ofCents(o.totalCents());
        //买家扣钱
        if (wallets.casDebit(payer.id(), amount) != 1)
            throw new BizException(ErrorCode.INSUFFICIENT_BALANCE);
        //商户收钱
        if (wallets.casCredit(merchant.id(), amount) != 1)
            throw new IllegalStateException("商户账户不存在");
        String biz = "shop-pay:" + id;
        //写入两条资金流水
        ledgers.insertLedger(
                new LedgerEntry(
                        ids.nextId(),
                        biz,
                        payer.id(),
                        buyer,
                        LedgerEntry.Direction.DEBIT,
                        amount,
                        wallets.findById(payer.id()).orElseThrow().available(),
                        LedgerEntry.RefType.COMMERCE_PAY,
                        id));
        ledgers.insertLedger(
                new LedgerEntry(
                        ids.nextId(),
                        biz,
                        merchant.id(),
                        -3,
                        LedgerEntry.Direction.CREDIT,
                        amount,
                        wallets.findById(merchant.id()).orElseThrow().available(),
                        LedgerEntry.RefType.COMMERCE_PAY,
                        id));
        // 与付款状态处在同一个本地事务中，任何一步失败都回滚付款、余额、流水和库存。
        //把每件商品的预占数量减少、已售数量增加。
        for (Line line : o.items()) catalog.commit(line.skuId(), line.quantity());
        // 同一事务中，将该订单的全部明细标记为已扣库存。
        orderItems.changeReservationStatus(o, "HELD", "COMMITTED");
        //已付款”的订单轨迹，原因是余额支付。
        events.insert(new OrderEventRow(null,id,"PENDING_PAYMENT","PAID","BALANCE_PAYMENT",null));
        return orders.find(id, buyer).orElseThrow();
    }
}
