package com.campusdash.entity.commerce;

/** 报价时保存交易版本。旧报价的 JSON 没有这个字段，读取后为 null。 */
public record QuoteLine(String productId, String skuId, String title, String specification,
                        long priceCents, int quantity, Long tradeVersion) {
    public Line toOrderLine() {
        return new Line(productId, skuId, title, specification, priceCents, quantity);
    }
}
