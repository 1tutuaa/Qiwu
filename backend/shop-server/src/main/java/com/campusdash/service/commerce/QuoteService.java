package com.campusdash.service.commerce;

import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Item;
import com.campusdash.entity.commerce.QuoteLine;
import com.campusdash.entity.commerce.Product;
import com.campusdash.entity.commerce.Quote;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.campusdash.mapper.commerce.CheckoutMapper;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.*;

/** 报价只形成快照，不占库存、不扣款；用户核对后才进入 OrderService。 */
@Service
public class QuoteService {

    @Autowired private CatalogMapper catalog;

    @Autowired private CheckoutMapper checkout;

    @Transactional(rollbackFor = Exception.class)
    public Quote quote(long buyer, List<Item> items, String address) {
        if (address == null || address.strip().length() < 5 || address.length() > 240)
            fail("INVALID_REQUEST", "请填写 5 至 240 字的完整收货地址");
        if (items == null || items.isEmpty() || items.size() > 20)
            fail("INVALID_REQUEST", "每单请选择 1 至 20 项商品");
        // 合并重复 SKU 并固定顺序。后续所有库存操作保持此顺序，减少多 SKU 反向加锁死锁。
        var quantities = new TreeMap<String, Integer>();
        for (Item i : items) {
            if (i == null
                    || i.skuId() == null
                    || !i.skuId().matches("[A-Za-z0-9_-]{1,40}")
                    || i.quantity() == null
                    || i.quantity() < 1
                    || i.quantity() > 20) fail("INVALID_REQUEST", "SKU 或购买数量不合法，每种商品最多 20 件");
            quantities.merge(i.skuId(), i.quantity(), Integer::sum);
        }
        List<QuoteLine> lines = new ArrayList<>();
        long total = 0;
        for (var entry : quantities.entrySet()) {
            int qty = entry.getValue();
            if (qty > 20) fail("INVALID_REQUEST", "同一 SKU 最多 20 件");
            Product p =
                    catalog.find(entry.getKey())
                            .orElseThrow(
                                    () ->
                                            new CommerceException(
                                                    "PRODUCT_UNAVAILABLE", "商品不存在或已下架"));
            if (p.available() < qty) fail("OUT_OF_STOCK", "商品库存不足，请调整数量");
            lines.add(
                    new QuoteLine(
                            p.productId(),
                            p.skuId(),
                            p.title(),
                            p.specification(),
                            p.priceCents(),
                            qty,
                            p.tradeVersion()));
            total = Math.addExact(total, Math.multiplyExact(p.priceCents(), qty));
        }
        String id = UUID.randomUUID().toString();
        //算报价确认单的过期时间：
        long expiry = checkout.now() + 300_000;
        Quote quote =
                new Quote(
                        id, buyer, address.strip(), List.copyOf(lines), total, expiry, null);
        checkout.insert(quote);
        return quote;
    }

    static void fail(String code, String text) {
        throw new CommerceException(code, text);
    }
}
