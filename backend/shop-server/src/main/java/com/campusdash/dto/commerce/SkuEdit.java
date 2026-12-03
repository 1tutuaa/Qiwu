package com.campusdash.dto.commerce;

import com.fasterxml.jackson.annotation.JsonCreator;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.math.BigDecimal;

/** 金额单位为分。管理端完整提交该 SKU 的价格、规格和在售状态。 */
public record SkuEdit(Long priceCents, String specification, Boolean active) {
    @JsonCreator
    public static SkuEdit fromJson(@JsonProperty("priceCents") BigDecimal price,
                                   @JsonProperty("specification") String specification,
                                   @JsonProperty("active") Boolean active) {
        // 避免 JSON 中的小数分被自动截断成另一个成交价。
        return new SkuEdit(price == null ? null : price.longValueExact(), specification, active);
    }
}
