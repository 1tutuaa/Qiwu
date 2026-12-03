package com.campusdash.mapper.commerce;

import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface OrderReconciliationMapper {
    /** 一行是订单和它的一条流水；订单还没有流水时，ledgerId 为空。 */
    record Row(long orderId, long buyerId, String status, long totalCents, long version,
               Long ledgerId, String bizNo, String refType, String direction, Long amount,
               Long userId, Long accountId, Long ownerId, String ownerType) {}

    /**
     * 时间只筛订单。一次普通 SELECT 读取同一快照里的订单、所有关联流水及钱包归属。
     * 两处 LEFT JOIN 分别保留没有流水的订单、找不到所属钱包的异常流水。
     */
    List<Row> findByOrderCreationTime(@Param("from") LocalDateTime from,
                                      @Param("to") LocalDateTime to);

    /** 按订单 ID 向后取一批待核订单，再关联其全部流水，避免把同一单拆到两批。 */
    List<Row> findPendingBatch(@Param("before") LocalDateTime before,
                               @Param("afterId") long afterId, @Param("limit") int limit);

    /** 只写入仍匹配的 (订单 ID, 核对时版本)，返回实际标记的订单数。 */
    int markPassed(@Param("orders") List<Row> orders);
}
