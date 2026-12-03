package com.campusdash.entity.commerce;

import java.util.List;
import com.baomidou.mybatisplus.annotation.*;
import com.campusdash.config.mybatis.LineListTypeHandler;
import com.campusdash.config.mybatis.TimestampMillisTypeHandler;

@TableName(value = "shop_quote", resultMap = "com.campusdash.mapper.commerce.CheckoutMapper.quoteMap")
public record Quote(
        @TableId(value = "id", type = IdType.INPUT) String quoteId,
        long buyerId,
        String address,
        @TableField(value = "items_json", typeHandler = LineListTypeHandler.class) List<QuoteLine> items,
        long totalCents,
        @TableField(typeHandler = TimestampMillisTypeHandler.class) long expiresAt,
        Long orderId) {}
