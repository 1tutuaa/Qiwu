package com.campusdash.entity.commerce;

public record Line(
        String productId,
        String skuId,
        String title,
        String specification,
        long priceCents,
        int quantity) {}
