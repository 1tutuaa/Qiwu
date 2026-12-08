package com.campusdash.dto.commerce;

import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Product;

import java.util.List;

/** 复用 Globex 的结构化搜索规格：硬条件先筛选，分页只作用于合格候选。 */
public record ProductSearch(
        String query,
        String category,
        Long maxPriceCents,
        String material,
        List<String> excludedMaterials,
        Integer minCapacityMl,
        boolean inStock,
        String after,
        int size) {
    public ProductSearch {
        query = query == null ? "" : query.strip();
        category = category == null ? "ALL" : category;
        material = material == null ? "" : material.strip();
        excludedMaterials = excludedMaterials == null ? List.of() : List.copyOf(excludedMaterials);
        after = after == null ? "" : after;
        if (query.length() > 120
                || category.isBlank()
                || category.length() > 30
                || (maxPriceCents != null && maxPriceCents < 0)
                || material.length() > 30
                || excludedMaterials.size() > 8
                || excludedMaterials.stream()
                        .anyMatch(s -> s == null || s.isBlank() || s.length() > 30)
                || (minCapacityMl != null && (minCapacityMl < 0 || minCapacityMl > 1000000))
                || !after.matches("[A-Za-z0-9_-]{0,40}")
                || size < 1
                || size > 100) throw new CommerceException("INVALID_REQUEST", "商品筛选条件不合法");
    }

    public record Page(List<Product> products, String nextCursor) {}
}
