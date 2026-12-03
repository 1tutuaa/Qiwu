package com.campusdash.entity.commerce;

import java.util.List;
import com.baomidou.mybatisplus.annotation.*;
import com.campusdash.config.mybatis.TimestampMillisTypeHandler;

@TableName(value = "shop_order", resultMap = "com.campusdash.mapper.commerce.OrderMapper.orderMap")
public record Order(
        @TableId(value = "id", type = IdType.INPUT) long orderId,
        long buyerId,
        String status,
        String address,
        @TableField(exist = false) List<Line> items,
        long totalCents,
        @TableField(typeHandler = TimestampMillisTypeHandler.class) long createdAt,
        @TableField(typeHandler = TimestampMillisTypeHandler.class) long expiresAt,
        @TableField(typeHandler = TimestampMillisTypeHandler.class) Long paidAt,
        String closeReason) {}
