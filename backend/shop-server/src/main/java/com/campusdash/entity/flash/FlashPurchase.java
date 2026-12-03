package com.campusdash.entity.flash;

import com.baomidou.mybatisplus.annotation.*;

@TableName("shop_flash_purchase")
public class FlashPurchase {
    private long activityId;
    private long buyerId;
    private long requestId;
    private long orderId;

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

    public long getRequestId() {
        return requestId;
    }

    public void setRequestId(long value) {
        this.requestId = value;
    }

    public long getOrderId() {
        return orderId;
    }

    public void setOrderId(long value) {
        this.orderId = value;
    }
}
