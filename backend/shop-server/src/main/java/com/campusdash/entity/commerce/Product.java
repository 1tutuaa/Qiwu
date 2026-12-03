package com.campusdash.entity.commerce;

public record Product(
        String productId,
        String skuId,
        String title,
        String category,
        String specification,
        String description,
        long priceCents,
        int available,
        String material,
        Integer capacityMl,
        long tradeVersion) {}
