package com.campusdash.entity.flash;

import com.baomidou.mybatisplus.annotation.*;

import java.time.Instant;

@TableName("shop_flash_activity")
public class FlashActivity {
    @TableId(type = IdType.INPUT)
    private long id;

    private String title;
    private String skuId;
    private long priceCents;
    private int stockTotal;
    private int remaining;
    private int released;
    private String status;
    private Instant startsAt;
    private Instant endsAt;

    public long getId() {
        return id;
    }

    public void setId(long value) {
        this.id = value;
    }

    public String getTitle() {
        return title;
    }

    public void setTitle(String value) {
        this.title = value;
    }

    public String getSkuId() {
        return skuId;
    }

    public void setSkuId(String value) {
        this.skuId = value;
    }

    public long getPriceCents() {
        return priceCents;
    }

    public void setPriceCents(long value) {
        this.priceCents = value;
    }

    public int getStockTotal() {
        return stockTotal;
    }

    public void setStockTotal(int value) {
        this.stockTotal = value;
    }

    public int getRemaining() {
        return remaining;
    }

    public void setRemaining(int value) {
        this.remaining = value;
    }

    public int getReleased() {
        return released;
    }

    public void setReleased(int value) {
        this.released = value;
    }

    public String getStatus() {
        return status;
    }

    public void setStatus(String value) {
        this.status = value;
    }

    public Instant getStartsAt() {
        return startsAt;
    }

    public void setStartsAt(Instant value) {
        this.startsAt = value;
    }

    public Instant getEndsAt() {
        return endsAt;
    }

    public void setEndsAt(Instant value) {
        this.endsAt = value;
    }
}
