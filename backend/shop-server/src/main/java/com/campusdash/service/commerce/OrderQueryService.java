package com.campusdash.service.commerce;

import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Event;
import com.campusdash.entity.commerce.Order;
import com.campusdash.mapper.commerce.CheckoutMapper;
import com.campusdash.mapper.commerce.OrderEventMapper;
import com.campusdash.entity.commerce.OrderEventRow;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.mapper.commerce.OrderMapper;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.util.List;
import java.util.Map;

/** 订单查询与归属检查。 */
@Service
public class OrderQueryService {

    @Autowired private OrderMapper orderMapper;

    @Autowired private CheckoutMapper checkout;

    @Autowired private OrderEventMapper events;

    public List<Order> mine(long buyerId) {
        return orderMapper.mine(buyerId);
    }

    public Order detail(long buyerId, long orderId) {
        return orderMapper
                .find(orderId, buyerId)
                .orElseThrow(() -> new CommerceException("ORDER_NOT_FOUND", "订单不存在"));
    }

    public Order receipt(long buyerId, String quoteId) {
        var quote = checkout.findQuote(buyerId, quoteId);
        return quote.filter(q -> q.orderId() != null)
                .flatMap(q -> orderMapper.find(q.orderId(), buyerId))
                .orElse(null);
    }

    public List<Event> timeline(long buyerId, long orderId) {
        detail(buyerId, orderId);
        return events.selectList(Wrappers.<OrderEventRow>lambdaQuery().eq(OrderEventRow::getOrderId,orderId)
                .orderByAsc(OrderEventRow::getId)).stream().map(e -> new Event(e.getFromStatus(),e.getToStatus(),
                e.getReason(),e.getCreatedAt().toEpochMilli())).toList();
    }

    public Map<String, Object> cancelPreview(long buyerId, long orderId) {
        Order order = detail(buyerId, orderId);
        return Map.of(
                "allowed",
                order.status().equals("PENDING_PAYMENT"),
                "status",
                order.status(),
                "orderId",
                order.orderId(),
                "reason",
                "仅待付款订单可取消，取消后释放库存");
    }
}
