package com.campusdash.service.commerce;

import com.campusdash.dto.commerce.ProductSearch;
import com.campusdash.dto.commerce.SkuEdit;
import com.campusdash.entity.commerce.Category;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Product;
import com.campusdash.mapper.commerce.CatalogMapper;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.util.List;

/** 商品详情按 SKU 读缓存，列表与搜索直接查库。 */
@Service
public class CatalogService {

    @Autowired private CatalogMapper catalogMapper;
    @Autowired private ProductDetailCache detailCache;
    @Value("${shop.catalog.editor-user-id:0}") private long editorUserId;

    public List<Category> categories() {
        return catalogMapper.categories();
    }

    public List<Product> search(String query, String category, Long maxPriceCents) {
        if (query.length() > 120
                || category.length() > 30
                || (maxPriceCents != null && maxPriceCents < 0)) {
            throw new CommerceException("INVALID_REQUEST", "商品筛选条件不合法");
        }
        return catalogMapper.search(query, category, maxPriceCents);
    }

    public Product find(String skuId) {
        if (!skuId.matches("[A-Za-z0-9_-]{1,40}")) {
            throw new CommerceException("INVALID_REQUEST", "SKU 格式不合法");
        }
        return detailCache.find(skuId)
                .orElseThrow(() -> new CommerceException("PRODUCT_UNAVAILABLE", "商品不存在或已下架"));
    }

    public ProductSearch.Page searchPage(ProductSearch search) {
        return catalogMapper.searchPage(search);
    }

    @Transactional
    public void editSku(long userId, String skuId, SkuEdit edit) {
        if (editorUserId <= 0 || editorUserId != userId)
            throw new CommerceException("FORBIDDEN", "需要商品管理权限");
        if (!skuId.matches("[A-Za-z0-9_-]{1,40}") || edit == null || edit.priceCents() == null
                || edit.priceCents() <= 0 || edit.active() == null || edit.specification() == null
                || edit.specification().isBlank() || edit.specification().length() > 100)
            throw new CommerceException("INVALID_REQUEST", "请填写有效 SKU、正整数分价格、规格和在售状态");
        int rows = catalogMapper.updateSku(skuId, edit.priceCents(), edit.specification().strip(), edit.active());
        if (rows == 0 && catalogMapper.selectById(skuId) == null)
            throw new CommerceException("PRODUCT_UNAVAILABLE", "SKU 不存在");

        // 更新若回滚，缓存仍有效。成功提交后再删 Redis 快照。
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override public void afterCommit() {
                detailCache.evictRedis(skuId);
            }
        });
    }
}
