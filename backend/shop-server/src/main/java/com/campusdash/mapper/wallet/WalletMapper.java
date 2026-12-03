package com.campusdash.mapper.wallet;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.common.Money;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.wallet.WalletAccount;
import org.apache.ibatis.annotations.Mapper;
import java.util.Optional;

@Mapper
public interface WalletMapper extends BaseMapper<WalletAccount> {
    default Optional<WalletAccount> findByOwner(long ownerId,AccountType type) {
        return Optional.ofNullable(selectOne(Wrappers.<WalletAccount>lambdaQuery()
                .eq(WalletAccount::getOwnerId,ownerId).eq(WalletAccount::getType,type)));
    }
    default Optional<WalletAccount> findById(long accountId) { return Optional.ofNullable(selectById(accountId)); }
    /** 资金转账统一按账户 ID 从小到大加锁，避免支付与退款锁顺序相反。 */
    default void lockForTransfer(long first,long second) {
        for(long id:new long[]{Math.min(first,second),Math.max(first,second)}) {
            if(selectOne(Wrappers.<WalletAccount>lambdaQuery().eq(WalletAccount::getId,id).last("FOR UPDATE"))==null)
                throw new IllegalStateException("钱包账户不存在");
        }
    }
    /** 同一条条件 UPDATE 检查余额并扣款，不能拆成先读后写。 */
    default int casDebit(long accountId,Money amount) {
        return update(null,Wrappers.<WalletAccount>lambdaUpdate().eq(WalletAccount::getId,accountId)
                .ge(WalletAccount::getAvailable,amount.cents())
                .setDecrBy(WalletAccount::getAvailable,amount.cents()).setIncrBy(WalletAccount::getVersion,1));
    }
    default int casCredit(long accountId,Money amount) {
        return update(null,Wrappers.<WalletAccount>lambdaUpdate().eq(WalletAccount::getId,accountId)
                .setIncrBy(WalletAccount::getAvailable,amount.cents()).setIncrBy(WalletAccount::getVersion,1));
    }
}
