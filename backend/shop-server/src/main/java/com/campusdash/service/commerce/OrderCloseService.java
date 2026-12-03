package com.campusdash.service.commerce;

import static com.campusdash.service.commerce.QuoteService.fail;

import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Line;
import com.campusdash.entity.commerce.Order;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.mapper.commerce.OrderItemMapper;
import com.campusdash.mapper.commerce.OrderEventMapper;

import java.util.List;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 用户取消和到期关闭共用库存释放逻辑。多实例/MQ 重投通过数据库订单锁与状态 CAS 去重。 */
@Service
public class OrderCloseService {

    @Autowired private OrderMapper orders;

    @Autowired private CatalogMapper catalog;
    @Autowired private OrderItemMapper orderItems;
    @Autowired private OrderEventMapper events;

    @Transactional(rollbackFor = Exception.class)
    public Order cancel(long buyer, long id) {
        Order o =
                orders.lock(id)//数据库行锁
                        .orElseThrow(() -> new CommerceException("ORDER_NOT_FOUND", "订单不存在"));
        if (o.buyerId() != buyer) fail("ORDER_NOT_FOUND", "订单不存在");
        if (o.status().equals("CANCELLED")) return o;
        if (!orders.markCancelled(id, false, "USER_CANCELLED"))
            fail("ORDER_NOT_CANCELLABLE", "仅待付款订单可以直接取消");
        release(id, o.items(), "USER_CANCELLED");
        return orders.find(id, buyer).orElseThrow();
    }

    @Transactional(rollbackFor = Exception.class)
    public boolean expire(long id) {
        if (!orders.markCancelled(id, true, "PAYMENT_TIMEOUT")) return false;
        release(id, orders.lines(id), "PAYMENT_TIMEOUT");
        return true;
    }

    private void release(long orderId, List<Line> lines, String reason) {
        for (Line line : lines) catalog.release(line.skuId(), line.quantity());
        orderItems.changeReservationStatus(orderId, lines.size(), "HELD", "RELEASED");
        events.insert(new OrderEventRow(null, orderId, "PENDING_PAYMENT", "CANCELLED", reason, null));
    }
}
