package com.campusdash.mapper;

import static org.junit.jupiter.api.Assertions.*;

import com.campusdash.common.Money;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.entity.auth.UserAccount;
import com.campusdash.entity.commerce.Line;
import com.campusdash.entity.commerce.QuoteLine;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.commerce.Quote;
import com.campusdash.mapper.auth.UserMapper;
import com.campusdash.mapper.commerce.CheckoutMapper;
import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.mapper.wallet.WalletMapper;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.transaction.annotation.Transactional;
import java.util.List;
import java.util.UUID;

/** 真实 MySQL：验证 MP CRUD、不可变数据映射、金额和时间类型；每个测试事务自动回滚。 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE,
        properties = "dash.mq.enabled=false")
@ActiveProfiles("test")
@Transactional
class MyBatisPlusMapperIT {
    @Autowired UserMapper users;
    @Autowired CheckoutMapper checkout;
    @Autowired OrderMapper orders;
    @Autowired WalletMapper wallets;
    @Autowired com.campusdash.mapper.commerce.OrderItemMapper orderItems;
    @Autowired com.campusdash.mapper.wallet.LedgerMapper ledgers;
    @Autowired com.campusdash.service.query.QueryWalletService walletQueries;
    @Autowired SnowflakeIdGenerator ids;

    @Test
    void base_mapper_crud_maps_user_credentials_and_boolean_fields() {
        long id = ids.nextId();
        var user = new UserAccount(id,"mp_"+UUID.randomUUID().toString().substring(0,12),"test-hash",true);
        assertEquals(1, users.insert(user));
        assertEquals(user, users.selectById(id));
        var disabled = new UserAccount(id,user.username(),"updated-hash",false);
        assertEquals(1, users.updateById(disabled));
        assertEquals(disabled, users.selectById(id));
        assertEquals(1, users.deleteById(id));
        assertNull(users.selectById(id));
    }

    @Test
    void quote_json_and_order_constructor_map_preserve_items_timestamps_and_null_paid_time() {
        long buyer = ids.nextId(), orderId = ids.nextId(), now = checkout.now();
        var items = List.of(new Line("mp-product","mp-sku","测试商品","规格",2999,2));
        var quote = new Quote(UUID.randomUUID().toString(),buyer,"映射测试地址",
                List.of(new QuoteLine("mp-product","mp-sku","测试商品","规格",2999,2,0L)),
                5998,now+300000,null);
        assertEquals(1,checkout.insert(quote));
        assertEquals(quote,checkout.selectById(quote.quoteId()));
        var order = new Order(orderId,buyer,"PENDING_PAYMENT",quote.address(),items,5998,now,now+900000,null,"");
        assertEquals(1,orders.insert(order));
        orderItems.insert(new com.campusdash.entity.commerce.OrderItemRow(orderId,"mp-sku","mp-product","测试商品","规格",2999,2));
        assertEquals("HELD", orderItems.selectOne(com.baomidou.mybatisplus.core.toolkit.Wrappers
                .<com.campusdash.entity.commerce.OrderItemRow>lambdaQuery()
                .eq(com.campusdash.entity.commerce.OrderItemRow::getOrderId, orderId)).getReservationStatus());
        assertEquals(order,orders.selectById(orderId));
        assertEquals(order,orders.lock(orderId).orElseThrow());
    }

    @Test
    void wallet_mapping_preserves_exact_cents_and_rejects_overdraft() {
        long userId = ids.nextId(), walletId = ids.nextId();
        wallets.insert(new com.campusdash.entity.wallet.WalletAccount(walletId,userId,com.campusdash.entity.wallet.AccountType.USER,Money.ZERO,Money.ZERO,0));
        assertEquals(1,wallets.casCredit(walletId,Money.ofCents(12345)));
        assertEquals(Money.ofCents(12345),wallets.findById(walletId).orElseThrow().available());
        assertEquals(1,wallets.casDebit(walletId,Money.ofCents(345)));
        assertEquals(Money.ofCents(12000),wallets.findById(walletId).orElseThrow().available());
        assertEquals(0,wallets.casDebit(walletId,Money.ofCents(12001)));
        assertEquals(Money.ofCents(12000),wallets.findById(walletId).orElseThrow().available());
    }

    @Test
    void buyer_scoped_quote_ids_and_ledger_paging_use_base_mapper_wrappers() {
        long buyer=ids.nextId(), other=ids.nextId();
        long expiry = checkout.now() + 300000;
        String first = UUID.randomUUID().toString(), second = UUID.randomUUID().toString();
        checkout.insert(new Quote(first, buyer, "测试地址一", List.of(), 0, expiry, null));
        checkout.insert(new Quote(second, other, "测试地址二", List.of(), 0, expiry, null));
        checkout.bindOrder(buyer, first, ids.nextId());
        checkout.bindOrder(other, second, ids.nextId());
        assertEquals(first, checkout.findQuote(buyer, first).orElseThrow().quoteId());
        assertEquals(second, checkout.findQuote(other, second).orElseThrow().quoteId());
        assertTrue(checkout.findQuote(buyer, second).isEmpty());
        for(int i=0;i<3;i++) {
            ledgers.insertLedger(new com.campusdash.entity.wallet.LedgerEntry(ids.nextId(),"page-"+UUID.randomUUID(),
                    ids.nextId(),buyer,com.campusdash.entity.wallet.LedgerEntry.Direction.DEBIT,
                    Money.ofCents(100),Money.ZERO,com.campusdash.entity.wallet.LedgerEntry.RefType.COMMERCE_PAY,ids.nextId()));
        }
        assertEquals(2,walletQueries.ledger(buyer,0,2).size());
        assertEquals(1,walletQueries.ledger(buyer,1,2).size());
        assertEquals(0,walletQueries.ledger(other,0,2).size());
        assertNotNull(walletQueries.ledger(buyer,0,2).get(0).time());
    }

}
