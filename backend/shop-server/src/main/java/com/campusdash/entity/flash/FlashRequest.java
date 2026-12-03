package com.campusdash.entity.flash;

import com.baomidou.mybatisplus.annotation.*;

import java.time.Instant;

@com.fasterxml.jackson.annotation.JsonIgnoreProperties({"resendCount", "retryDelayMs"})
@TableName("shop_flash_request")
public class FlashRequest {
    @TableId(type = IdType.INPUT)
    private long id;

    private long activityId;
    private long buyerId;
    private String requestKey;
    private String address;
    private String status;
    private Long orderId;
    private String failureCode;
    private boolean compensated;
    private Instant createdAt;
    private Instant updatedAt;

    public long getId() {
        return id;
    }

    public void setId(long value) {
        this.id = value;
    }

    public long getActivityId() {
        return activityId;
    }

    public void setActivityId(long value) {
        this.activityId = value;
    }

    public long getBuyerId() {
        return buyerId;
    }

    public void setBuyerId(long value) {
        this.buyerId = value;
    }

    public String getRequestKey() {
        return requestKey;
    }

    public void setRequestKey(String value) {
        this.requestKey = value;
    }

    public String getAddress() {
        return address;
    }

    public void setAddress(String value) {
        this.address = value;
    }

    public String getStatus() {
        return status;
    }

    public void setStatus(String value) {
        this.status = value;
    }

    public Long getOrderId() {
        return orderId;
    }

    public void setOrderId(Long value) {
        this.orderId = value;
    }

    public String getFailureCode() {
        return failureCode;
    }

    public void setFailureCode(String value) {
        this.failureCode = value;
    }

    public boolean getCompensated() {
        return compensated;
    }

    public void setCompensated(boolean value) {
        this.compensated = value;
    }

    public Instant getCreatedAt() {
        return createdAt;
    }

    public void setCreatedAt(Instant value) {
        this.createdAt = value;
    }

    public Instant getUpdatedAt() {
        return updatedAt;
    }

    public void setUpdatedAt(Instant value) {
        this.updatedAt = value;
    }
}
