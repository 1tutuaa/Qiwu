package com.campusdash.entity.wallet;
import com.baomidou.mybatisplus.annotation.*;
import java.time.*;
import com.campusdash.common.Money;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.wallet.LedgerEntry.Direction;
import com.campusdash.entity.wallet.LedgerEntry.RefType;
import com.campusdash.config.mybatis.MoneyTypeHandler;

@TableName(value="wallet_ledger", autoResultMap=true)
public class WalletLedgerRow {
    @TableId(value="id", type=IdType.INPUT)
    private long id;
    private String bizNo;
    private long accountId;
    private long userId;
    private Direction direction;
    @TableField(typeHandler=MoneyTypeHandler.class)
    private Money amount;
    @TableField(typeHandler=MoneyTypeHandler.class)
    private Money balanceAfter;
    private RefType refType;
    private long refId;
    private Instant createdAt;
    public WalletLedgerRow() {}
    public WalletLedgerRow(long id, String bizNo, long accountId, long userId, Direction direction, Money amount, Money balanceAfter, RefType refType, long refId, Instant createdAt) {
        this.id=id;
        this.bizNo=bizNo;
        this.accountId=accountId;
        this.userId=userId;
        this.direction=direction;
        this.amount=amount;
        this.balanceAfter=balanceAfter;
        this.refType=refType;
        this.refId=refId;
        this.createdAt=createdAt;
    }
    public long getId() { return id; }
    public void setId(long value) { this.id=value; }
    public String getBizNo() { return bizNo; }
    public void setBizNo(String value) { this.bizNo=value; }
    public long getAccountId() { return accountId; }
    public void setAccountId(long value) { this.accountId=value; }
    public long getUserId() { return userId; }
    public void setUserId(long value) { this.userId=value; }
    public Direction getDirection() { return direction; }
    public void setDirection(Direction value) { this.direction=value; }
    public Money getAmount() { return amount; }
    public void setAmount(Money value) { this.amount=value; }
    public Money getBalanceAfter() { return balanceAfter; }
    public void setBalanceAfter(Money value) { this.balanceAfter=value; }
    public RefType getRefType() { return refType; }
    public void setRefType(RefType value) { this.refType=value; }
    public long getRefId() { return refId; }
    public void setRefId(long value) { this.refId=value; }
    public Instant getCreatedAt() { return createdAt; }
    public void setCreatedAt(Instant value) { this.createdAt=value; }
}
