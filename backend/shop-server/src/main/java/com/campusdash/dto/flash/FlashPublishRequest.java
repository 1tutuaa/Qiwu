package com.campusdash.dto.flash;

import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.flash.FlashActivity;

import java.time.Instant;
import java.time.temporal.ChronoUnit;

/** 活动 ID 由发布方为本次发布选定，重试时复用同一 ID 和参数。 */
public record FlashPublishRequest(String title, String skuId, long priceCents, int stockTotal,
                                  Instant startsAt, Instant endsAt) {
    public FlashPublishRequest {
        if (title != null) title = title.strip();
        if (startsAt != null) startsAt = startsAt.truncatedTo(ChronoUnit.MILLIS);
        if (endsAt != null) endsAt = endsAt.truncatedTo(ChronoUnit.MILLIS);
    }

    public void validate() {
        if (title == null || title.isBlank() || title.length() > 100
                || skuId == null || !skuId.matches("[A-Za-z0-9_-]{1,40}")
                || priceCents <= 0 || stockTotal <= 0 || startsAt == null || endsAt == null)
            throw new CommerceException("INVALID_REQUEST", "请提供有效的活动名称、SKU、价格、名额和起止时间");
        if (!startsAt.isBefore(endsAt))
            throw new CommerceException("INVALID_REQUEST", "活动结束时间须晚于开始时间");
    }

    public FlashActivity newActivity(long id) {
        var activity = new FlashActivity();
        activity.setId(id);
        activity.setTitle(title);
        activity.setSkuId(skuId);
        activity.setPriceCents(priceCents);
        activity.setStockTotal(stockTotal);
        activity.setRemaining(stockTotal);
        activity.setStartsAt(startsAt);
        activity.setEndsAt(endsAt);
        activity.setStatus("PREPARING");
        return activity;
    }

    public static FlashPublishRequest from(FlashActivity a) {
        return new FlashPublishRequest(a.getTitle(), a.getSkuId(), a.getPriceCents(), a.getStockTotal(),
                a.getStartsAt(), a.getEndsAt());
    }
}
