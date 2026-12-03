package com.campusdash.commerce;

import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.service.auth.AuthService;
import com.campusdash.service.commerce.OrderReconciliationService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.test.context.transaction.TestTransaction;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import javax.sql.DataSource;
import java.time.LocalDateTime;

import static org.hamcrest.Matchers.containsString;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties = {"shop.reconciliation.user-id=42", "dash.mq.enabled=false"})
@ActiveProfiles("test")
@AutoConfigureMockMvc
@Transactional
class OrderReconciliationIT {
    private static final String URL = "/api/shop/reconciliation/orders";
    private static final String FROM = "2098-11-10T00:00:00";
    private static final String TO = "2098-11-11T00:00:00";

    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate db;
    @Autowired SnowflakeIdGenerator ids;
    @Autowired AuthService auth;
    @Autowired OrderReconciliationService reconciliation;
    @Autowired DataSource dataSource;
    @Autowired PlatformTransactionManager transactions;

    private String token;
    private long buyer;
    private long buyerWallet;

    @BeforeEach
    void prepare() {
        token = auth.login(42);
        buyer = ids.nextId();
        buyerWallet = ids.nextId(); // 账户 ID 和所有者 ID 是两个不同的字段。
        db.update("INSERT INTO wallet_account (id,owner_id,owner_type) VALUES (?,?,'USER')", buyerWallet, buyer);
    }

    @AfterEach
    void cleanBuyer() {
        // 跨轮测试需要真实提交各批事务；只清理这个测试买家的造数。
        if (!TestTransaction.isActive()) {
            db.update("DELETE l FROM wallet_ledger l JOIN shop_order o ON o.id=l.ref_id WHERE o.buyer_id=?", buyer);
            db.update("DELETE FROM shop_order WHERE buyer_id=?", buyer);
            db.update("DELETE FROM wallet_account WHERE id=?", buyerWallet);
        }
    }

    private long order(String state, String createdAt) {
        long id = ids.nextId();
        db.update("""
                INSERT INTO shop_order (id,buyer_id,status,address,total_cents,created_at,expires_at)
                VALUES (?,?,?,'测试地址',2000,?,DATE_ADD(?, INTERVAL 15 MINUTE))
                """, id, buyer, state, createdAt, createdAt);
        return id;
    }

    private void entry(long order, String type, String direction, long account, long owner, int amount) {
        String prefix = type.equals("COMMERCE_PAY") ? "shop-pay:" : "shop-refund:";
        db.update("""
                INSERT INTO wallet_ledger (id,biz_no,account_id,user_id,direction,amount,balance_after,
                                           ref_type,ref_id,created_at)
                VALUES (?,?,?,?,?,?,0,?,?,'2098-11-11 00:02:00')
                """, ids.nextId(), prefix + order, account, owner, direction, amount, type, order);
    }

    private ResultActions report() throws Exception {
        return mvc.perform(get(URL).header("Authorization", "Bearer " + token).param("from", FROM).param("to", TO))
                .andExpect(status().isOk()).andExpect(jsonPath("$.code").value("OK"));
    }

    @Test
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void nightScanPagesWholeOrdersAndLeavesFailuresForTheNextRun() throws Exception {
        var midnight = LocalDateTime.parse(TO);
        long failed = order("PAID", FROM);
        long refunded = order("REFUNDED", FROM);
        entry(refunded, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 2000);
        entry(refunded, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        entry(refunded, "COMMERCE_REFUND", "DEBIT", 3, -3, 2000);
        entry(refunded, "COMMERCE_REFUND", "CREDIT", buyerWallet, buyer, 2000);
        long other = order("PENDING_PAYMENT", FROM);
        long today = order("PENDING_PAYMENT", TO);

        var first = reconciliation.checkPendingBatch(midnight, failed - 1, 2);
        assertEquals(new OrderReconciliationService.Batch(refunded, 2, 1, 1), first);
        var second = reconciliation.checkPendingBatch(midnight, first.lastId(), 2);
        assertEquals(new OrderReconciliationService.Batch(other, 1, 1, 0), second);
        assertNull(db.queryForObject("SELECT last_reconciled_version FROM shop_order WHERE id=?", Long.class, today));

        // 从头再扫会重试有差异的订单；补齐两条流水后才能通过。
        assertEquals(1, reconciliation.checkPendingBatch(midnight, failed - 1, 2).mismatched());
        entry(failed, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 2000);
        entry(failed, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        assertEquals(1, reconciliation.checkPendingBatch(midnight, failed - 1, 2).marked());
        assertEquals(0, reconciliation.checkPendingBatch(midnight, failed - 1, 2).checked());

        // 即使版本已核过，手动接口也应发现只改流水引入的差异。
        db.update("DELETE FROM wallet_ledger WHERE ref_id=? AND direction='CREDIT'", failed);
        report().andExpect(jsonPath("$.data.checkedOrders").value(3))
                .andExpect(jsonPath("$.data.mismatchedOrders").value(1));
    }

    @Test
    void lateCommitBehindTheCursorIsPickedUpWhenTheNextNightRestarts() throws Exception {
        long late = ids.nextId();
        var midnight = LocalDateTime.parse(TO);
        var independent = new TransactionTemplate(transactions);
        independent.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        // 较小 ID 的旧单留在独立连接中不提交，先让另一个事务核对后面的订单。
        try (var connection = dataSource.getConnection();
             var insert = connection.prepareStatement("""
                     INSERT INTO shop_order(id,buyer_id,status,address,total_cents,created_at,expires_at)
                     VALUES (?,42,'PENDING_PAYMENT','late',100,'2098-11-08','2098-11-09')
                     """)) {
            connection.setAutoCommit(false);
            insert.setLong(1, late);
            insert.executeUpdate();
            long laterId = order("PENDING_PAYMENT", FROM);
            var first = reconciliation.checkPendingBatch(midnight, late - 1, 1);
            assertEquals(laterId, first.lastId());
            connection.commit();
            assertEquals(0, reconciliation.checkPendingBatch(midnight, laterId, 1).checked());
            var nextNight = independent.execute(status ->
                    reconciliation.checkPendingBatch(midnight.plusDays(1), late - 1, 1));
            assertEquals(new OrderReconciliationService.Batch(late, 1, 1, 0), nextNight);
        } finally {
            independent.executeWithoutResult(status -> db.update("DELETE FROM shop_order WHERE id=?", late));
        }
    }

    @Test
    void timeWindowSelectsOrdersAndIncludesLaterPaymentsAndRefunds() throws Exception {
        order("PENDING_PAYMENT", FROM);
        order("CANCELLED", FROM);
        long paid = order("PAID", "2098-11-10 23:59:59.999");
        long refunded = order("REFUNDED", "2098-11-10 23:58:00");
        for (long id : new long[]{paid, refunded}) {
            entry(id, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 2000);
            entry(id, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        }
        entry(refunded, "COMMERCE_REFUND", "DEBIT", 3, -3, 2000);
        entry(refunded, "COMMERCE_REFUND", "CREDIT", buyerWallet, buyer, 2000);
        order("PAID", TO); // 下一天零点的订单缺流水，本次不查它。
        report().andExpect(jsonPath("$.data.checkedOrders").value(4))
                .andExpect(jsonPath("$.data.matchedOrders").value(4))
                .andExpect(jsonPath("$.data.mismatchedOrders").value(0))
                .andExpect(jsonPath("$.data.issues").isEmpty());
    }

    @Test
    void reportsMissingExtraAndIncorrectEntriesOncePerOrder() throws Exception {
        long pending = order("PENDING_PAYMENT", FROM);
        entry(pending, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 2000);
        long paid = order("PAID", FROM);
        entry(paid, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 1900);
        entry(paid, "COMMERCE_PAY", "CREDIT", 3, -3, 1900);
        long refund = order("REFUNDED", FROM);
        entry(refund, "COMMERCE_PAY", "DEBIT", buyerWallet, buyer, 2000);
        entry(refund, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        entry(refund, "COMMERCE_REFUND", "DEBIT", 3, -3, 2000);
        report().andExpect(jsonPath("$.data.mismatchedOrders").value(3))
                .andExpect(jsonPath("$.data.issues[0].reason", containsString("多出流水")))
                .andExpect(jsonPath("$.data.issues[1].reason", containsString("应为 2000 分，实际 1900 分")))
                .andExpect(jsonPath("$.data.issues[2].orderId").value(Long.toString(refund)))
                .andExpect(jsonPath("$.data.issues[2].reason", containsString("缺少退款买家收入流水")));
    }

    @Test
    void validatesBusinessNumberWalletOwnerAndDuplicateEntries() throws Exception {
        long id = order("PAID", FROM);
        entry(id, "COMMERCE_PAY", "DEBIT", 3, buyer, 2000);  // user_id 看似正确，钱包实际属于商户。
        entry(id, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        db.update("UPDATE wallet_ledger SET biz_no='wrong' WHERE ref_id=? AND direction='CREDIT'", id);
        entry(id, "COMMERCE_PAY", "CREDIT", 3, -3, 2000);
        report().andExpect(jsonPath("$.data.mismatchedOrders").value(1))
                .andExpect(jsonPath("$.data.issues[0].reason", containsString("实际钱包")))
                .andExpect(jsonPath("$.data.issues[0].reason", containsString("业务号")))
                .andExpect(jsonPath("$.data.issues[0].reason", containsString("应有 1 条，实际 2 条")));
    }

    @Test
    void validatesCallerAndTimeRange() throws Exception {
        mvc.perform(get(URL).param("from", FROM).param("to", TO)).andExpect(status().isUnauthorized());
        String other = auth.login(buyer);
        mvc.perform(get(URL).header("Authorization", "Bearer " + other).param("from", FROM).param("to", TO))
                .andExpect(jsonPath("$.code").value("FORBIDDEN"));
        for (String badStart : new String[]{TO, "2098-11-12T00:00:00", "no-date"}) {
            mvc.perform(get(URL).header("Authorization", "Bearer " + token).param("from", badStart).param("to", TO))
                    .andExpect(jsonPath("$.code").value("INVALID_REQUEST"));
        }
        mvc.perform(get(URL).header("Authorization", "Bearer " + token).param("from", FROM))
                .andExpect(jsonPath("$.code").value("INVALID_REQUEST"));
        report().andExpect(jsonPath("$.data.checkedOrders").value(0));
    }
}
