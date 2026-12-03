package com.campusdash.entity.wallet;

import com.campusdash.common.BizException;
import com.campusdash.common.ErrorCode;
import com.campusdash.common.Money;
import com.baomidou.mybatisplus.annotation.*;
import com.campusdash.config.mybatis.MoneyTypeHandler;

/** 钱包余额快照，资金变动同时记录流水。 */
@TableName(value="wallet_account",autoResultMap=true)
public class WalletAccount {

    @TableId(type=IdType.INPUT)
    private long id;
    private long ownerId;
    @TableField("owner_type")
    private AccountType type;
    @TableField(typeHandler=MoneyTypeHandler.class)
    private Money available;
    @TableField(typeHandler=MoneyTypeHandler.class)
    private Money frozen;
    private long version;

    public WalletAccount() {}
    public WalletAccount(
            long id, long ownerId, AccountType type, Money available, Money frozen, long version) {
        this.id = id;
        this.ownerId = ownerId;
        this.type = type;
        this.available = available;
        this.frozen = frozen;
        this.version = version;
    }

    /**
     * 资金转出：available 减少，账户总额随之减少（与 DEBIT 流水一一对应）。 业务对象先校验一次尽早失败，真正的并发安全靠 SQL 的 "UPDATE ... WHERE
     * available >= amount" 带条件 CAS。
     */
    public void transferOut(Money amount) {
        if (available.compareTo(amount) < 0) {
            throw new BizException(
                    ErrorCode.INSUFFICIENT_BALANCE,
                    "available=" + available + " required=" + amount);
        }
        this.available = this.available.minus(amount);
        this.version++;
    }

    /** 资金转入：available 增加（与 CREDIT 流水一一对应） */
    public void transferIn(Money amount) {
        this.available = this.available.plus(amount);
        this.version++;
    }

    /** 账户总额 = 可用 + 冻结，对账时与流水净额比对 */
    public Money total() {
        return available.plus(frozen);
    }

    public long id() {
        return id;
    }

    public long ownerId() {
        return ownerId;
    }

    public AccountType type() {
        return type;
    }

    public Money available() {
        return available;
    }

    public Money frozen() {
        return frozen;
    }

    public long version() {
        return version;
    }
    public long getId() { return id; }
    public void setId(long value) { this.id=value; }
    public long getOwnerId() { return ownerId; }
    public void setOwnerId(long value) { this.ownerId=value; }
    public AccountType getType() { return type; }
    public void setType(AccountType value) { this.type=value; }
    public Money getAvailable() { return available; }
    public void setAvailable(Money value) { this.available=value; }
    public Money getFrozen() { return frozen; }
    public void setFrozen(Money value) { this.frozen=value; }
    public long getVersion() { return version; }
    public void setVersion(long value) { this.version=value; }
}
