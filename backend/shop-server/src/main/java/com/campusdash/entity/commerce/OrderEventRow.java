package com.campusdash.entity.commerce;
import com.baomidou.mybatisplus.annotation.*;
import java.time.*;
import com.campusdash.common.Money;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.wallet.LedgerEntry.Direction;
import com.campusdash.entity.wallet.LedgerEntry.RefType;
import com.campusdash.config.mybatis.MoneyTypeHandler;

@TableName(value="shop_order_event", autoResultMap=true)
public class OrderEventRow {
    @TableId(value="id", type=IdType.AUTO)
    private Long id;
    private long orderId;
    private String fromStatus;
    private String toStatus;
    private String reason;
    private Instant createdAt;
    public OrderEventRow() {}
    public OrderEventRow(Long id, long orderId, String fromStatus, String toStatus, String reason, Instant createdAt) {
        this.id=id;
        this.orderId=orderId;
        this.fromStatus=fromStatus;
        this.toStatus=toStatus;
        this.reason=reason;
        this.createdAt=createdAt;
    }
    public Long getId() { return id; }
    public void setId(Long value) { this.id=value; }
    public long getOrderId() { return orderId; }
    public void setOrderId(long value) { this.orderId=value; }
    public String getFromStatus() { return fromStatus; }
    public void setFromStatus(String value) { this.fromStatus=value; }
    public String getToStatus() { return toStatus; }
    public void setToStatus(String value) { this.toStatus=value; }
    public String getReason() { return reason; }
    public void setReason(String value) { this.reason=value; }
    public Instant getCreatedAt() { return createdAt; }
    public void setCreatedAt(Instant value) { this.createdAt=value; }
}
