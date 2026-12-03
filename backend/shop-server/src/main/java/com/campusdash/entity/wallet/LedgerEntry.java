package com.campusdash.entity.wallet;

import com.campusdash.common.Money;

/** 资金变动记录。同一次商城付款分别记录买家支出和商户收入；
 * bizNo、accountId、direction 的联合唯一索引防止重复记账。 */
public record LedgerEntry(
        long id,
        String bizNo,
        long accountId,//发生资金变动的钱包账户 ID
        long userId,	//该钱包所属者的 ID
        Direction direction,
        Money amount,//本次流动金额
        Money balanceAfter,//	本次变动后的可用余额
        RefType refType,//	关联业务的类型
        long refId) {

    public enum Direction {
        /** 借：资金流出该账户 */
        DEBIT,
        /** 贷：资金流入该账户 */
        CREDIT
    }

    public enum RefType {
        /** 商城余额付款，refId 对应订单 ID。 */
        COMMERCE_PAY,
        /** 商城整单余额退款。 */
        COMMERCE_REFUND
    }
}
