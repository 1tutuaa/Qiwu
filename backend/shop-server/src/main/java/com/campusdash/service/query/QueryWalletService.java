package com.campusdash.service.query;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.campusdash.dto.wallet.WalletQueryBalanceView;
import com.campusdash.dto.wallet.WalletQueryLedgerView;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.wallet.LedgerEntry.RefType;
import com.campusdash.entity.wallet.WalletLedgerRow;
import com.campusdash.mapper.wallet.LedgerMapper;
import com.campusdash.mapper.wallet.WalletMapper;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import java.util.List;

@Service
public class QueryWalletService {
    @Autowired private WalletMapper wallets;
    @Autowired private LedgerMapper ledgers;
    public WalletQueryBalanceView balance(long userId) {
        return wallets.findByOwner(userId,AccountType.USER)
                .map(a -> new WalletQueryBalanceView(a.available().cents(),a.frozen().cents()))
                .orElse(new WalletQueryBalanceView(0,0));
    }
    public List<WalletQueryLedgerView> ledger(long userId,int page,int size) {
        var query=Wrappers.<WalletLedgerRow>lambdaQuery().eq(WalletLedgerRow::getUserId,userId)
                .in(WalletLedgerRow::getRefType,RefType.COMMERCE_PAY,RefType.COMMERCE_REFUND)
                .orderByDesc(WalletLedgerRow::getCreatedAt,WalletLedgerRow::getId);
        var result=ledgers.selectPage(new Page<WalletLedgerRow>((long)Math.max(page,0)+1,
                Math.min(Math.max(size,1),50),false),query);
        return result.getRecords().stream().map(row -> new WalletQueryLedgerView(row.getCreatedAt(),
                row.getDirection().name(),row.getAmount().cents(),row.getRefType().name(),row.getRefId(),row.getBizNo())).toList();
    }
}
