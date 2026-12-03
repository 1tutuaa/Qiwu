package com.campusdash.service.commerce;

import static com.campusdash.service.commerce.QuoteService.fail;

import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Line;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.commerce.Quote;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.campusdash.mapper.commerce.CheckoutMapper;
import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.mapper.commerce.OrderItemMapper;
import com.campusdash.mapper.commerce.OrderEventMapper;
import com.campusdash.integration.messaging.OrderTimeoutMessages;

import jakarta.annotation.PostConstruct;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 报价回执、库存和订单在同一事务中提交。 */
@Service
public class OrderService {

    @Autowired private CatalogMapper catalog;

    @Autowired private CheckoutMapper checkout;

    @Autowired private OrderMapper orders;
    @Autowired private OrderItemMapper orderItems;
    @Autowired private OrderEventMapper events;

    @Autowired private OrderTimeoutMessages timeouts;

    @Autowired private SnowflakeIdGenerator ids;

    private long paymentMillis;

    @Transactional(rollbackFor = Exception.class)
    public Order place(long buyer, String quoteId) {
        if (quoteId == null
                || quoteId.isBlank()
                || quoteId.length() > 40) fail("INVALID_REQUEST", "确认单编号格式不正确");
        Quote q =
                checkout.lockQuote(quoteId, buyer)
                        .orElseThrow(
                                () -> new CommerceException("QUOTE_NOT_FOUND", "确认单不存在或不属于当前用户"));
        // 已成交的报价即使过期，也应返回原订单。
        if (q.orderId() != null) return orders.find(q.orderId(), buyer).orElseThrow();
        long id = ids.nextId();
        checkout.bindOrder(buyer, quoteId, id);
        if (q.expiresAt() <= checkout.now()) fail("QUOTE_EXPIRED", "报价已过期，请重新生成确认单");
        for (QuoteLine line : q.items()) {
            if (catalog.reserveStock(line) != 1)
                fail("STOCK_OR_PRICE_CHANGED", "商品库存、交易信息或在售状态已变化，请重新生成确认单");
        }
        long now = checkout.now(), expires = now + paymentMillis;
        Order order =
                new Order(
                        id,
                        buyer,
                        "PENDING_PAYMENT",
                        q.address(),
                        q.items().stream().map(QuoteLine::toOrderLine).toList(),
                        q.totalCents(),
                        now,
                        expires,
                        null,
                        "");
        orders.insert(order);
        for (Line line : order.items()) {
            orderItems.insert(new OrderItemRow(id,line.skuId(),line.productId(),line.title(),line.specification(),line.priceCents(),line.quantity()));
        }
        events.insert(new OrderEventRow(null,id,"","PENDING_PAYMENT","PLACED",null));
        timeouts.sendAfterCommit(id, expires);
        return order;
    }

    @Value("${shop.payment-timeout-seconds:900}")
    private long seconds;

    @PostConstruct
    private void initializeDependencies() {
        this.paymentMillis = seconds * 1000;
    }
}
