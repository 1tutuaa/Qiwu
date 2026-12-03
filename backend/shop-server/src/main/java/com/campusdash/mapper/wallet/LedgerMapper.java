package com.campusdash.mapper.wallet;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.campusdash.entity.wallet.LedgerEntry;
import com.campusdash.entity.wallet.WalletLedgerRow;
import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface LedgerMapper extends BaseMapper<WalletLedgerRow> {
    default void insertLedger(LedgerEntry entry) {
        insert(new WalletLedgerRow(entry.id(),entry.bizNo(),entry.accountId(),entry.userId(),entry.direction(),
                entry.amount(),entry.balanceAfter(),entry.refType(),entry.refId(),null));
    }
}
