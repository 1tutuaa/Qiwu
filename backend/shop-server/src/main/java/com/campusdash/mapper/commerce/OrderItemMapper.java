package com.campusdash.mapper.commerce;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.commerce.OrderItemRow;
import org.apache.ibatis.annotations.Mapper;
@Mapper
public interface OrderItemMapper extends BaseMapper<OrderItemRow> {
    default void changeReservationStatus(Order order, String from, String to) {
        changeReservationStatus(order.orderId(), order.items().size(), from, to);
    }
    default void changeReservationStatus(long orderId, int expectedItems, String from, String to) {
        int changed = update(null, Wrappers.<OrderItemRow>lambdaUpdate()
                .eq(OrderItemRow::getOrderId, orderId)
                .eq(OrderItemRow::getReservationStatus, from)
                .set(OrderItemRow::getReservationStatus, to));
        if (changed == 0 || changed != expectedItems)
            throw new IllegalStateException("订单明细的预占状态不一致，事务回滚");
    }
}
