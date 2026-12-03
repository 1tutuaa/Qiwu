package com.campusdash.commerce;

import com.campusdash.dto.flash.FlashPublishRequest;
import com.campusdash.dto.commerce.SkuEdit;
import com.campusdash.service.commerce.CatalogService;
import com.campusdash.service.commerce.ProductDetailCache;
import com.campusdash.entity.flash.FlashActivity;

import static org.junit.jupiter.api.Assertions.*;

import com.campusdash.common.BizException;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.config.CommerceSchema;
import com.campusdash.integration.messaging.DelayMessageService;
import com.campusdash.integration.messaging.OrderTimeoutMessages;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import com.campusdash.dto.commerce.ProductSearch;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.Category;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Item;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.commerce.Product;
import com.campusdash.entity.commerce.Quote;
import com.campusdash.mapper.commerce.CatalogMapper;
import com.campusdash.mapper.commerce.CheckoutMapper;
import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.service.commerce.OrderCloseService;
import com.campusdash.service.commerce.OrderQueryService;
import com.campusdash.service.commerce.OrderService;
import com.campusdash.service.commerce.OrderReconciliationService;
import com.campusdash.mapper.commerce.OrderReconciliationMapper;
import com.campusdash.service.commerce.PaymentService;
import com.campusdash.service.commerce.QuoteService;
import com.campusdash.service.commerce.RefundService;
import com.campusdash.service.flash.FlashSaleTransactions;
import com.campusdash.service.flash.FlashRedisService;

import org.junit.jupiter.api.*;
import org.springframework.context.annotation.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.*;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.*;
import java.util.concurrent.*;
import java.util.function.IntFunction;

import javax.sql.DataSource;

/** 真实 MySQL 事务验收。自建 Spring 上下文，不启动后台定时器，也不重置演示用户余额。 */
class CommerceFlowIT {

    @Configuration
    @EnableTransactionManagement
    @Import({
        com.campusdash.config.MyBatisPlusConfiguration.class,
        CatalogService.class,
        ProductDetailCache.class,
        com.campusdash.service.commerce.RefundService.class,
        com.campusdash.service.flash.FlashSaleTransactions.class,
        com.campusdash.service.flash.FlashSaleService.class,
        com.campusdash.service.flash.FlashRedisService.class,
        QuoteService.class,
        OrderService.class,
        OrderReconciliationService.class,
        OrderTimeoutMessages.class,
        OrderQueryService.class,
        PaymentService.class,
        OrderCloseService.class
    })
    static class Config {
        @Bean
        Executor applicationTaskExecutor() { return Runnable::run; }

        @Bean
        DelayMessageService delayMessages() {
            return mock(DelayMessageService.class);
        }

        @Bean(destroyMethod = "destroy")
        org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory
                redisConnectionFactory() {
            return new org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory(
                    "127.0.0.1", Integer.parseInt(System.getenv().getOrDefault("SHOP_TEST_REDIS_PORT", "6380")));
        }

        @Bean
        org.springframework.data.redis.core.StringRedisTemplate flashRedis(
                org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory
                        factory) {
            return new org.springframework.data.redis.core.StringRedisTemplate(factory);
        }

        @Bean
        DataSource dataSource() {
            var ds = new DriverManagerDataSource();
            ds.setUrl(
                    System.getenv()
                            .getOrDefault(
                                    "SHOP_TEST_JDBC_URL",
                                    "jdbc:mysql://127.0.0.1:3307/campus_dash_test?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai"));
            ds.setUsername(
                    System.getenv().getOrDefault("SPRING_DATASOURCE_USERNAME", "campus_dash"));
            ds.setPassword(System.getenv("SPRING_DATASOURCE_PASSWORD"));
            return ds;
        }

        @Bean
        JdbcTemplate jdbc(DataSource ds) {
            return new JdbcTemplate(ds);
        }

        @Bean
        DataSourceTransactionManager transactionManager(DataSource ds) {
            return new DataSourceTransactionManager(ds);
        }

        @Bean
        CommerceSchema commerceSchema(DataSource ds) {
            return com.campusdash.support.TestBeans.create(
                    CommerceSchema.class, new String[] {"dataSource"}, ds);
        }

        @Bean
        SnowflakeIdGenerator ids() {
            return new SnowflakeIdGenerator(29);
        }
    }

    static AnnotationConfigApplicationContext context;

    static JdbcTemplate db;

    static QuoteService quotes;

    static OrderService place;

    static PaymentService pay;

    static OrderCloseService close;

    long buyer;

    String prefix, skuA, skuB;

    List<Long> buyers = new ArrayList<>();

    @BeforeAll
    static void start() {
        context = new AnnotationConfigApplicationContext();
        context.getEnvironment()
                .getPropertySources()
                .addFirst(
                        new org.springframework.core.env.MapPropertySource(
                                "flash-test",
                                Map.of(
                                        "shop.flash.publisher-user-id", "42",
                                        "shop.catalog.editor-user-id", "42",
                                        "shop.flash.outbox-lease-ms", "1000",
                                        "shop.flash.redis-prefix",
                                        "shop:flash:{it"
                                                + UUID.randomUUID().toString().replace("-", "")
                                                + "}:")));
        context.register(Config.class);
        context.refresh();
        db = context.getBean(JdbcTemplate.class);
        quotes = context.getBean(QuoteService.class);
        place = context.getBean(OrderService.class);
        pay = context.getBean(PaymentService.class);
        close = context.getBean(OrderCloseService.class);
    }

    @AfterAll
    static void stop() {
        if (context != null) context.close();
    }

    @BeforeEach
    void seed() {
        reset(context.getBean(DelayMessageService.class));
        prefix = "IT" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        skuA = prefix + "A";
        skuB = prefix + "B";
        buyer = context.getBean(SnowflakeIdGenerator.class).nextId();
        buyers.add(buyer);
        db.update(
                "INSERT INTO wallet_account(id,owner_id,owner_type,available,frozen,version)"
                        + " VALUES(?,?,'USER',100000,0,0)",
                buyer,
                buyer);
        db.update("INSERT INTO shop_product VALUES(?,?,'KITCHEN','测试商品',TRUE)", prefix, "测试商品");
        for (String sku : List.of(skuA, skuB)) {
            db.update("INSERT INTO shop_sku(id,product_id,specification,price_cents,active,available) VALUES(?,?,'测试规格',1000,TRUE,10)", sku, prefix);
        }
    }

    @Test
    void new_category_is_listed_and_filters_products_without_registration() {
        var catalog = context.getBean(CatalogMapper.class);
        db.update("UPDATE shop_product SET category=? WHERE id=?", prefix, prefix);
        assertTrue(catalog.categories().contains(new Category(prefix, prefix)));
        assertEquals(
                Set.of(skuA, skuB),
                new HashSet<>(
                        catalog.search("", prefix, null).stream().map(Product::skuId).toList()));
        db.update("UPDATE shop_product SET active=FALSE WHERE id=?", prefix);
        assertFalse(catalog.categories().stream().anyMatch(c -> c.code().equals(prefix)));
    }

    Quote quote(String sku, int qty) {
        return quotes.quote(buyer, List.of(new Item(sku, qty)), "集成测试地址一号楼");
    }

    Order place(Quote q) {
        return place.place(buyer, q.quoteId());
    }

    int stock(String sku, String column) {
        return db.queryForObject(
                "SELECT " + column + " FROM shop_sku WHERE id=?", Integer.class, sku);
    }

    long balance() {
        return db.queryForObject(
                "SELECT available FROM wallet_account WHERE id=?", Long.class, buyer);
    }

    @AfterEach
    void cleanup() {
        var redis = context.getBean(org.springframework.data.redis.core.StringRedisTemplate.class);
        var isolated =
                context.getBean(com.campusdash.service.flash.FlashRedisService.class).prefix();
        assertTrue(isolated.startsWith("shop:flash:{it"));
        try (var keys =
                redis.scan(
                        org.springframework.data.redis.core.ScanOptions.scanOptions()
                                .match(isolated + "*")
                                .count(100)
                                .build())) {
            var batch = new ArrayList<String>();
            keys.forEachRemaining(batch::add);
            if (!batch.isEmpty()) redis.delete(batch);
        }
        for (long activity :
                db.queryForList(
                        "SELECT id FROM shop_flash_activity WHERE sku_id IN (SELECT id FROM"
                                + " shop_sku WHERE product_id=?)",
                        Long.class,
                        prefix)) {
            context.getBean(org.springframework.data.redis.core.StringRedisTemplate.class)
                    .delete(
                            context.getBean(com.campusdash.service.flash.FlashRedisService.class)
                                    .key(activity));
            db.update("DELETE FROM shop_flash_purchase WHERE activity_id=?", activity);
            db.update("DELETE FROM shop_flash_request WHERE activity_id=?", activity);
            db.update("DELETE FROM shop_flash_activity WHERE id=?", activity);
        }
        // 只清理本测试的唯一买家/SKU；付款产生的商户增额一起恢复，保证账本不遗留差额。
        for (long user : buyers) {
            for (long id :
                    db.queryForList(
                            "SELECT id FROM shop_order WHERE buyer_id=?", Long.class, user)) {
                Long credit =
                        db.queryForObject(
                                "SELECT COALESCE(SUM(CASE WHEN direction='CREDIT' THEN amount ELSE"
                                        + " -amount END),0) FROM wallet_ledger WHERE ref_id=? AND"
                                        + " account_id=3 AND ref_type IN"
                                        + " ('COMMERCE_PAY','COMMERCE_REFUND')",
                                Long.class,
                                id);
                db.update("UPDATE wallet_account SET available=available-? WHERE id=3", credit);
                db.update(
                        "DELETE FROM wallet_ledger WHERE ref_id=? AND ref_type IN"
                                + " ('COMMERCE_PAY','COMMERCE_REFUND')",
                        id);
                for (String table :
                        List.of("shop_order_item", "shop_order_event"))
                    db.update("DELETE FROM " + table + " WHERE order_id=?", id);
            }
            db.update("DELETE FROM shop_order WHERE buyer_id=?", user);
            db.update("DELETE FROM shop_quote WHERE buyer_id=?", user);
            db.update("DELETE FROM wallet_account WHERE id=?", user);
        }
        db.update("DELETE FROM shop_sku WHERE product_id=?", prefix);
        db.update("DELETE FROM shop_product WHERE id=?", prefix);
    }

    List<Object> parallel(int count, IntFunction<Object> action) throws Exception {
        var gate = new CountDownLatch(1);
        var pool = Executors.newFixedThreadPool(count);
        try {
            List<Future<Object>> futures = new ArrayList<>();
            for (int i = 0; i < count; i++) {
                final int index = i;
                futures.add(
                        pool.submit(
                                () -> {
                                    gate.await();
                                    try {
                                        return action.apply(index);
                                    } catch (CommerceException e) {
                                        return e.code();
                                    }
                                }));
            }
            gate.countDown();
            List<Object> result = new ArrayList<>();
            for (var f : futures) result.add(f.get(30, TimeUnit.SECONDS));
            return result;
        } finally {
            pool.shutdownNow();
        }
    }

    String itemReservation(long orderId, String sku) {
        return db.queryForObject("SELECT reservation_status FROM shop_order_item WHERE order_id=? AND sku_id=?",
                String.class, orderId, sku);
    }

    @Test
    void normal_order_reserves_then_payment_moves_balanced_funds_once() throws Exception {
        Quote q = quote(skuA, 2);
        assertEquals(10, stock(skuA, "available"));
        assertEquals(100000, balance());
        Order o = place(q);
        assertEquals("PENDING_PAYMENT", o.status());
        assertEquals("HELD", itemReservation(o.orderId(), skuA));
        assertEquals(8, stock(skuA, "available"));
        assertEquals(2, stock(skuA, "reserved"));
        assertEquals(100000, balance());
        var paid = parallel(6, i -> pay.pay(buyer, o.orderId()));
        assertTrue(paid.stream().allMatch(x -> x instanceof Order));
        assertEquals("COMMITTED", itemReservation(o.orderId(), skuA));
        assertEquals(98000, balance());
        assertEquals(0, stock(skuA, "reserved"));
        assertEquals(2, stock(skuA, "sold"));
        assertEquals(
                2,
                db.queryForObject(
                        "SELECT COUNT(*) FROM wallet_ledger WHERE biz_no=?",
                        Integer.class,
                        "shop-pay:" + o.orderId()));
        assertFalse(close.expire(o.orderId()));
    }

    @Test
    void quote_is_one_order_even_with_concurrent_submissions_and_after_expiry() throws Exception {
        Quote q = quote(skuA, 1);
        var query = context.getBean(OrderQueryService.class);
        assertNull(query.receipt(buyer, q.quoteId()));
        var results = parallel(8, i -> place(q));
        assertEquals(1, results.stream().map(x -> ((Order)x).orderId()).distinct().count());
        long id = ((Order)results.getFirst()).orderId();
        assertEquals(1, db.queryForObject("SELECT COUNT(*) FROM shop_order WHERE buyer_id=?", Integer.class, buyer));
        assertEquals(9, stock(skuA, "available"));
        db.update("UPDATE shop_quote SET expires_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?", q.quoteId());
        assertEquals(id, place(q).orderId());
        assertEquals(id, query.receipt(buyer, q.quoteId()).orderId());
        assertNull(query.receipt(buyer + 1, q.quoteId()));
        assertNotEquals(id, place(quote(skuA, 1)).orderId());
    }

    @Test
    void schema_upgrade_keeps_existing_quote_and_successful_receipt() {
        Quote q = quote(skuA, 1);
        String key = UUID.randomUUID().toString();
        Order order = place(q);
        // 模拟升级前的表结构，确认重复执行升级不会丢失报价和幂等回执。
        db.execute(
                "ALTER TABLE shop_quote ADD COLUMN snapshot_hash VARCHAR(64) NOT NULL DEFAULT ''");
        var schema = context.getBean(CommerceSchema.class);
        db.execute("""
                CREATE TABLE shop_order_request (
                    buyer_id BIGINT NOT NULL, request_key VARCHAR(80) NOT NULL,
                    quote_id VARCHAR(40) NOT NULL, order_id BIGINT,
                    PRIMARY KEY(buyer_id,request_key)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
                """);
        String insertReceipt = "INSERT INTO shop_order_request VALUES(?,?,?,?)";
        db.update(insertReceipt, buyer, key, q.quoteId(), order.orderId());
        db.execute("ALTER TABLE shop_quote ADD request_key VARCHAR(80), ADD UNIQUE KEY uq_quote_buyer_request(buyer_id,request_key)");
        String alias = UUID.randomUUID().toString();
        db.update(insertReceipt, buyer, alias, q.quoteId(), order.orderId());
        assertThrows(IllegalStateException.class, schema::afterPropertiesSet);
        assertEquals(2, db.queryForObject("SELECT COUNT(*) FROM shop_order_request", Integer.class));
        db.update("DELETE FROM shop_order_request WHERE buyer_id=? AND request_key=?", buyer, alias);
        schema.afterPropertiesSet();
        assertEquals(0, db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema=DATABASE() AND table_name='shop_order_request'
                """, Integer.class));
        schema.afterPropertiesSet();
        assertEquals(
                0,
                db.queryForObject(
                        "SELECT COUNT(*) FROM information_schema.columns WHERE"
                                + " table_schema=DATABASE() AND table_name='shop_quote' AND"
                                + " column_name='snapshot_hash'",
                        Integer.class));
        assertEquals(order.orderId(), place(q).orderId());
        assertEquals(9, stock(skuA, "available"));
    }

    @Test
    void last_item_only_one_buyer_wins() throws Exception {
        db.update("UPDATE shop_sku SET available=1 WHERE id=?", skuA);
        List<Quote> offers = new ArrayList<>();
        for (int i = 0; i < 10; i++) {
            long user = buyer + i + 100;
            buyers.add(user);
            offers.add(quotes.quote(user, List.of(new Item(skuA, 1)), "竞争测试地址一号楼"));
        }
        var outcomes =
                parallel(
                        10,
                        i -> {
                            Quote q = offers.get(i);
                            return place.place(
                                    q.buyerId(), q.quoteId());
                        });
        assertEquals(1, outcomes.stream().filter(Order.class::isInstance).count());
        assertEquals(0, stock(skuA, "available"));
        assertEquals(1, stock(skuA, "reserved"));
    }

    @Test
    void second_sku_failure_rolls_back_first_reservation_and_all_order_writes() {
        Quote q = quotes.quote(buyer, List.of(new Item(skuA, 2), new Item(skuB, 2)), "事务回滚测试地址");
        db.update("UPDATE shop_sku SET available=0 WHERE id=?", skuB);
        assertThrows(CommerceException.class, () -> place(q));
        assertEquals(10, stock(skuA, "available"));
        assertEquals(0, stock(skuA, "reserved"));
        assertEquals(
                0,
                db.queryForObject(
                        "SELECT COUNT(*) FROM shop_order WHERE buyer_id=?", Integer.class, buyer));
    }

    @Test
    void payment_rolls_back_all_lines_when_one_reservation_state_is_wrong() {
        var q = quotes.quote(buyer, List.of(new Item(skuA, 1), new Item(skuB, 2)), "多件订单测试地址");
        var o = place(q);
        db.update("UPDATE shop_order_item SET reservation_status='RELEASED' WHERE order_id=? AND sku_id=?",
                o.orderId(), skuB);
        assertThrows(IllegalStateException.class, () -> pay.pay(buyer, o.orderId()));
        assertEquals("PENDING_PAYMENT", db.queryForObject("SELECT status FROM shop_order WHERE id=?",
                String.class, o.orderId()));
        assertEquals("HELD", itemReservation(o.orderId(), skuA));
        assertEquals(100000, balance());
        assertEquals(1, stock(skuA, "reserved"));
        assertEquals(2, stock(skuB, "reserved"));
    }

    @Test
    void quote_version_detects_reverted_edits_but_allows_other_orders_to_reserve_stock() {
        var catalog = context.getBean(CatalogService.class);
        var q = quote(skuA, 1);
        var original = q.items().getFirst();
        assertEquals(0L, original.tradeVersion());
        var order = place(quote(skuA, 1));
        assertEquals(0, stock(skuA, "trade_version"));
        place(q);

        var old = quotes.quote(buyer, List.of(new Item(skuA, 1), new Item(skuB, 1)), "多件订单测试地址");
        var b = old.items().getLast();
        catalog.editSku(42, skuB, new SkuEdit(b.priceCents(), "改过的规格", true));
        catalog.editSku(42, skuB, new SkuEdit(b.priceCents(), b.specification(), true));
        assertEquals(2, stock(skuB, "trade_version"));
        assertEquals("STOCK_OR_PRICE_CHANGED", assertThrows(CommerceException.class,
                () -> place(old)).code());
        assertEquals(8, stock(skuA, "available")); // 第一项的预占也回滚。

        catalog.editSku(42, skuA, new SkuEdit(1300L, original.specification(), true));
        assertEquals(1, stock(skuA, "trade_version"));
        assertEquals(1000, pay.pay(buyer, order.orderId()).totalCents());
    }

    @Test
    void sku_edit_evicts_redis_after_commit_and_preserves_version_on_noop_or_delist() {
        var catalog = context.getBean(CatalogService.class);
        assertEquals(1000, catalog.find(skuA).priceCents());
        String key = "shop:product:detail:" + skuA.toUpperCase(Locale.ROOT);
        var changed = new SkuEdit(1250L, "新规格", true);
        var snapshot = new TransactionTemplate(context.getBean(DataSourceTransactionManager.class));
        try {
            assertEquals("FORBIDDEN", assertThrows(CommerceException.class,
                    () -> catalog.editSku(buyer, skuA, changed)).code());
            snapshot.executeWithoutResult(tx -> {
                catalog.editSku(42, skuA, changed);
                assertTrue(cache().hasKey(key));
                tx.setRollbackOnly();
            });
            assertTrue(cache().hasKey(key));
            assertEquals(0, stock(skuA, "trade_version"));
            catalog.editSku(42, skuA.toLowerCase(Locale.ROOT), changed);
            assertFalse(cache().hasKey(key));
            assertEquals(1250, catalog.find(skuA).priceCents()); // 提交后首次读取即见新价格。
            catalog.editSku(42, skuA, changed);
            var q = quote(skuA, 1);
            assertEquals(1250, q.totalCents());
            catalog.editSku(42, skuA, new SkuEdit(1250L, "新规格", false));
            assertEquals(1, stock(skuA, "trade_version"));
            assertEquals("STOCK_OR_PRICE_CHANGED", assertThrows(CommerceException.class,
                    () -> place(q)).code());
        } finally {
            cache().delete(key);
        }
    }

    @Test
    void legacy_quote_without_version_works_until_trade_terms_change() {
        var old = quote(skuA, 1);
        var stale = quote(skuA, 1);
        db.update("UPDATE shop_quote SET items_json=JSON_REMOVE(items_json,'$[0].tradeVersion') WHERE id IN (?,?)",
                old.quoteId(), stale.quoteId());
        place(old);
        // 模拟升级前已改过价：交易版本的初始值仍为 0，旧报价必须核对单价。
        db.update("UPDATE shop_sku SET price_cents=1100 WHERE id=?", skuA);
        assertEquals("STOCK_OR_PRICE_CHANGED", assertThrows(CommerceException.class,
                () -> place(stale)).code());
        context.getBean(CatalogService.class).editSku(42, skuA, new SkuEdit(1000L, "不同规格", true));
        assertEquals("STOCK_OR_PRICE_CHANGED", assertThrows(CommerceException.class,
                () -> place(stale)).code());
    }

    @Test
    void expired_or_repriced_quotes_cannot_place() {
        Quote q = quote(skuA, 1);
        context.getBean(CatalogService.class).editSku(42, skuA,
                new SkuEdit(1100L, q.items().getFirst().specification(), true));
        assertEquals(
                "STOCK_OR_PRICE_CHANGED",
                assertThrows(CommerceException.class, () -> place(q))
                        .code());
        Quote next = quote(skuA, 1);
        db.update(
                "UPDATE shop_quote SET expires_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?",
                next.quoteId());
        assertEquals(
                "QUOTE_EXPIRED",
                assertThrows(
                                CommerceException.class,
                                () -> place(next))
                        .code());
        assertEquals(2, db.queryForObject("""
                SELECT COUNT(*) FROM shop_quote WHERE id IN (?,?) AND order_id IS NULL
                """, Integer.class, q.quoteId(), next.quoteId()));
        assertEquals(10, stock(skuA, "available"));
    }

    private void verifyTimeoutSent(Order order) {
        var sender = context.getBean(DelayMessageService.class);
        verify(sender).send("shop-payment-timeout", "shop-timeout:" + order.orderId(),
                "{\"orderId\":\"" + order.orderId() + "\"}", java.time.Instant.ofEpochMilli(order.expiresAt()));
        verifyNoMoreInteractions(sender);
    }

    @Test
    void only_a_new_committed_order_schedules_a_timeout() {
        var sender = context.getBean(DelayMessageService.class);
        var transaction = new org.springframework.transaction.support.TransactionTemplate(
                context.getBean(DataSourceTransactionManager.class));
        var q = quote(skuA, 1);
        String key = UUID.randomUUID().toString();
        transaction.executeWithoutResult(status -> {
            place(q);
            verifyNoInteractions(sender);
            status.setRollbackOnly();
        });
        verifyNoInteractions(sender);
        var order = transaction.execute(status -> {
            var created = place(q);
            verifyNoInteractions(sender);
            return created;
        });
        assertEquals(order.orderId(), place(q).orderId());
        verifyTimeoutSent(order);
    }

    @Test
    void unpaid_timeout_releases_exactly_once_and_cannot_be_paid() throws Exception {
        var sender = context.getBean(DelayMessageService.class);
        doThrow(new IllegalStateException("模拟超时消息投递失败")).when(sender)
                .send(anyString(), anyString(), anyString(), any());
        Order o = place(quote(skuA, 3));
        verifyTimeoutSent(o);
        // 提前送达的消息无效。
        assertFalse(close.expire(o.orderId()));
        db.update(
                "UPDATE shop_order SET expires_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?",
                o.orderId());
        var mapper = context.getBean(OrderMapper.class);
        assertTrue(mapper.expired(100).contains(o.orderId()));
        var outcomes = parallel(9, i -> {
            if (i == 8) return pay.pay(buyer, o.orderId());
            if (i % 2 == 0 && !mapper.expired(100).contains(o.orderId())) return false;
            return close.expire(o.orderId());
        });
        assertEquals(1, outcomes.stream().filter(Boolean.TRUE::equals).count());
        assertEquals("ORDER_NOT_PAYABLE", outcomes.get(8));
        assertEquals("RELEASED", itemReservation(o.orderId(), skuA));
        assertThrows(CommerceException.class, () -> pay.pay(buyer, o.orderId()));
        assertEquals(10, stock(skuA, "available"));
        assertEquals(0, stock(skuA, "reserved"));
        assertEquals(100000, balance());
    }

    @Test
    void payment_racing_cancel_cannot_both_win() throws Exception {
        Order o = place(quote(skuA, 1));
        parallel(2, i -> i == 0 ? pay.pay(buyer, o.orderId()) : close.cancel(buyer, o.orderId()));
        Order actual = context.getBean(OrderMapper.class).find(o.orderId(), buyer).orElseThrow();
        if (actual.status().equals("PAID")) {
            assertEquals(99000, balance());
            assertEquals(9, stock(skuA, "available"));
            assertEquals(1, stock(skuA, "sold"));
        } else {
            assertEquals("CANCELLED", actual.status());
            assertEquals(100000, balance());
            assertEquals(10, stock(skuA, "available"));
        }
        assertEquals(0, stock(skuA, "reserved"));
    }

    @Test
    void insufficient_balance_rolls_back_payment_and_other_buyer_cannot_operate() {
        Order o = place(quote(skuA, 1));
        db.update("UPDATE wallet_account SET available=0 WHERE id=?", buyer);
        assertThrows(BizException.class, () -> pay.pay(buyer, o.orderId()));
        assertEquals(
                "PENDING_PAYMENT",
                context.getBean(OrderMapper.class).find(o.orderId(), buyer).orElseThrow().status());
        assertEquals(1, stock(skuA, "reserved"));
        assertEquals(
                "ORDER_NOT_FOUND",
                assertThrows(CommerceException.class, () -> pay.pay(buyer + 1, o.orderId()))
                        .code());
        assertEquals(
                "ORDER_NOT_FOUND",
                assertThrows(CommerceException.class, () -> close.cancel(buyer + 1, o.orderId()))
                        .code());
        assertEquals(
                "QUOTE_NOT_FOUND",
                assertThrows(
                                CommerceException.class,
                                () -> {
                                    Quote q = quote(skuB, 1);
                                    place.place(
                                            buyer + 1, q.quoteId());
                                })
                        .code());
        close.cancel(buyer, o.orderId());
        assertEquals(10, stock(skuA, "available"));
    }

    @Test
    void filtered_search_reaches_beyond_first_hundred_and_cursor_has_no_duplicates() {
        CatalogMapper catalog = context.getBean(CatalogMapper.class);
        for (int i = 0; i < 101; i++) {
            String sku = prefix + String.format("%03d", i);
            db.update(
                    "INSERT INTO shop_sku(id,product_id,specification,price_cents,active,available) VALUES(?,?,?,1000,TRUE,10)",
                    sku,
                    prefix,
                    i == 100 ? "唯一榨汁机" + prefix : prefix + "普通规格");
        }
        var exact =
                catalog.searchPage(
                        new ProductSearch(
                                "唯一榨汁机" + prefix, "ALL", null, "", List.of(), null, false, "", 8));
        assertEquals(prefix + "100", exact.products().getFirst().skuId());
        assertEquals(prefix + "100", catalog.find(prefix + "100").orElseThrow().skuId());
        Set<String> ids = new HashSet<>();
        String cursor = "";
        int pages = 0;
        do {
            var page =
                    catalog.searchPage(
                            new ProductSearch(
                                    prefix, "ALL", null, "", List.of(), null, false, cursor, 20));
            for (var p : page.products()) assertTrue(ids.add(p.skuId()), "游标不能重复商品");
            cursor = page.nextCursor();
            pages++;
        } while (cursor != null && pages < 10);
        assertEquals(101, ids.size());
        assertEquals(6, pages);
    }

    @Test
    void hard_filters_exclude_unknown_material_and_apply_before_pagination() {
        CatalogMapper catalog = context.getBean(CatalogMapper.class);
        db.update("UPDATE shop_sku SET specification=? WHERE id IN (?,?)", prefix, skuA, skuB);
        db.update("UPDATE shop_sku SET material='不锈钢',capacity_ml=1500 WHERE id=?", skuA);
        var known = catalog.find(skuA).orElseThrow();
        assertEquals("不锈钢", known.material());
        assertEquals(1500, known.capacityMl().intValue());
        var unknown = catalog.find(skuB).orElseThrow();
        assertEquals("", unknown.material());
        assertNull(unknown.capacityMl());
        for (var filters : List.of(
                new ProductSearch(prefix, "ALL", null, "不锈钢", List.of(), null, false, "", 8),
                new ProductSearch(prefix, "ALL", null, "", List.of("塑料"), null, false, "", 8),
                new ProductSearch(prefix, "ALL", null, "", List.of(), 1500, false, "", 8))) {
            assertEquals(List.of(skuA), catalog.searchPage(filters).products().stream().map(Product::skuId).toList());
        }
        var page =
                catalog.searchPage(
                        new ProductSearch(
                                prefix, "ALL", 1000L, "", List.of("塑料"), 1200, true, "", 8));
        assertEquals(List.of(skuA), page.products().stream().map(Product::skuId).toList());
        assertTrue(
                catalog.searchPage(
                                new ProductSearch(
                                        prefix, "ALL", 999L, "", List.of(), null, false, "", 8))
                        .products()
                        .isEmpty());
        db.update("UPDATE shop_sku SET available=0 WHERE id=?", skuA);
        assertTrue(
                catalog.searchPage(
                                new ProductSearch(
                                        prefix, "ALL", 1000L, "不锈钢", List.of(), null, true, "", 8))
                        .products()
                        .isEmpty());
    }

    @Test
    void receipt_query_survives_new_service_instance_and_enforces_owner() {
        var q = quote(skuA, 1);
        String key = UUID.randomUUID().toString();
        var original = place(q);
        // 模拟 HTTP 回执丢失后新的 API 实例，只从数据库读回执，不依赖 Java 对象内存。
        var fresh =
                new org.mybatis.spring.SqlSessionTemplate(
                                context.getBean(org.apache.ibatis.session.SqlSessionFactory.class))
                        .getMapper(com.campusdash.mapper.commerce.CheckoutMapper.class);
        assertEquals(original.orderId(), fresh.findQuote(buyer, q.quoteId()).orElseThrow().orderId());
        assertTrue(fresh.findQuote(buyer + 1, q.quoteId()).isEmpty());
        assertEquals(original.orderId(), place(q).orderId());
        assertEquals(9, stock(skuA, "available"));
    }

    @Test
    void paymentAndRefundEachNeedTheirOwnReconciliationVersion() {
        var reconciliation = context.getBean(OrderReconciliationService.class);
        var mapper = context.getBean(OrderReconciliationMapper.class);
        long id = place(quote(skuA, 2)).orderId();
        var midnight = java.time.LocalDate.now(java.time.ZoneId.of("Asia/Shanghai")).plusDays(1).atStartOfDay();

        assertEquals(1, reconciliation.checkPendingBatch(midnight, id - 1, 1).marked());
        pay.pay(buyer, id);
        var paid = mapper.findPendingBatch(midnight, id - 1, 1).getFirst();
        assertEquals(1, paid.version());
        assertEquals(1, reconciliation.checkPendingBatch(midnight, id - 1, 1).marked());
        context.getBean(RefundService.class).refund(buyer, id);

        // 模拟另一个 Worker 迟来写回旧快照：版本 1 已失效，不能替退款后的版本 2 盖章。
        assertEquals(0, mapper.markPassed(List.of(paid)));
        assertEquals(1L, db.queryForObject("SELECT last_reconciled_version FROM shop_order WHERE id=?", Long.class, id));
        assertEquals(1, reconciliation.checkPendingBatch(midnight, id - 1, 1).marked());
        assertEquals(2L, db.queryForObject("SELECT last_reconciled_version FROM shop_order WHERE id=?", Long.class, id));
        assertEquals(2L, db.queryForObject("SELECT version FROM shop_order WHERE id=?", Long.class, id));
    }

    @Test
    void refund_is_atomic_and_idempotent() throws Exception {
        var order = place(quote(skuA, 2));
        pay.pay(buyer, order.orderId());
        var refund = context.getBean(RefundService.class);
        var result = parallel(8, i -> refund.refund(buyer, order.orderId()));
        assertTrue(
                result.stream()
                        .allMatch(
                                o ->
                                        o instanceof Order
                                                && ((Order) o).status().equals("REFUNDED")));
        assertEquals(100000, balance());
        assertEquals(10, stock(skuA, "available"));
        assertEquals(0, stock(skuA, "sold"));
        assertEquals(
                2,
                db.queryForObject(
                        "SELECT COUNT(*) FROM wallet_ledger WHERE biz_no=?",
                        Integer.class,
                        "shop-refund:" + order.orderId()));
        assertThrows(CommerceException.class, () -> pay.pay(buyer, order.orderId()));
        assertEquals("REFUNDED", itemReservation(order.orderId(), skuA));
    }

    @Test
    void refund_rejects_other_buyer_and_unpaid_order() {
        var order = place(quote(skuA, 1));
        var refunds = context.getBean(RefundService.class);
        assertThrows(CommerceException.class, () -> refunds.refund(buyer + 1, order.orderId()));
        assertThrows(CommerceException.class, () -> refunds.refund(buyer, order.orderId()));
    }

    @Test
    void refund_failure_rolls_back_money_and_ledgers() {
        var order = place(quote(skuA, 1));
        pay.pay(buyer, order.orderId());
        long paidBalance = balance();
        db.update("UPDATE shop_sku SET sold=0 WHERE id=?", skuA);
        try {
            assertThrows(
                    IllegalStateException.class,
                    () -> context.getBean(RefundService.class).refund(buyer, order.orderId()));
            assertEquals(paidBalance, balance());
            assertEquals(
                    "PAID",
                    context.getBean(OrderMapper.class)
                            .find(order.orderId(), buyer)
                            .orElseThrow()
                            .status());
            assertEquals(
                    0,
                    db.queryForObject(
                            "SELECT COUNT(*) FROM wallet_ledger WHERE biz_no=?",
                            Integer.class,
                            "shop-refund:" + order.orderId()));
        } finally {
            db.update("UPDATE shop_sku SET sold=1 WHERE id=?", skuA);
        }
    }

    @Test
    void insufficient_merchant_balance_does_not_partially_refund() {
        var order = place(quote(skuA, 1));
        pay.pay(buyer, order.orderId());
        long amount =
                db.queryForObject("SELECT available FROM wallet_account WHERE id=3", Long.class);
        db.update("UPDATE wallet_account SET available=0 WHERE id=3");
        try {
            assertThrows(
                    CommerceException.class,
                    () -> context.getBean(RefundService.class).refund(buyer, order.orderId()));
            assertEquals(99000, balance());
        } finally {
            db.update("UPDATE wallet_account SET available=? WHERE id=3", amount);
        }
    }

    long activity(int quantity) {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        flash().publish(42, id, publication(quantity));
        return id;
    }

    FlashPublishRequest publication(int quantity) {
        long now = context.getBean(CheckoutMapper.class).now();
        return new FlashPublishRequest("测试活动", skuA, 100, quantity,
                java.time.Instant.ofEpochMilli(now - 1000), java.time.Instant.ofEpochMilli(now + 60000));
    }

    com.campusdash.service.flash.FlashSaleService flash() {
        return context.getBean(com.campusdash.service.flash.FlashSaleService.class);
    }

    com.campusdash.service.flash.FlashRedisService tickets() {
        return context.getBean(com.campusdash.service.flash.FlashRedisService.class);
    }

    org.springframework.data.redis.core.StringRedisTemplate cache() {
        return context.getBean(org.springframework.data.redis.core.StringRedisTemplate.class);
    }

    com.campusdash.entity.flash.FlashRequest submit(long a) {
        return flash().submit(buyer, a, UUID.randomUUID().toString(), "测试地址");
    }

    int requestCount(long a) {
        return db.queryForObject(
                "SELECT COUNT(*) FROM shop_flash_request WHERE activity_id=?", Integer.class, a);
    }

    int purchaseCount(long a) {
        return db.queryForObject(
                "SELECT COUNT(*) FROM shop_flash_purchase WHERE activity_id=?", Integer.class, a);
    }

    String redisStock(long a) {
        return tickets().snapshot(a).get("stock").toString();
    }

    void drain(long activity) {
        for (var record : claimDeliveries(activity))
            flash().consume(activity, record);
    }

    List<FlashRedisService.Delivery> claimDeliveries(long activity) {
        return tickets().claimBatch(activity).stream().map(FlashRedisService.Claim::delivery).toList();
    }

    void makeDue(long activity, long requestId) {
        assertNotNull(cache().opsForZSet().score(tickets().outboxKey(activity), Long.toString(requestId)));
        cache().opsForZSet().add(tickets().outboxKey(activity), Long.toString(requestId), 0);
    }

    @Test
    void flash_entry_and_cached_receipt_do_not_access_database_even_for_retries_and_rejections() {
        long a = activity(1);
        var service = new com.campusdash.service.flash.FlashSaleService();
        var tx = org.mockito.Mockito.mock(com.campusdash.service.flash.FlashSaleTransactions.class);
        var requests = org.mockito.Mockito.mock(com.campusdash.mapper.flash.FlashRequestMapper.class);
        var activities = org.mockito.Mockito.mock(com.campusdash.mapper.flash.FlashActivityMapper.class);
        org.springframework.test.util.ReflectionTestUtils.setField(service, "tx", tx);
        org.springframework.test.util.ReflectionTestUtils.setField(service, "requests", requests);
        org.springframework.test.util.ReflectionTestUtils.setField(service, "activities", activities);
        org.springframework.test.util.ReflectionTestUtils.setField(service, "redis", tickets());
        org.springframework.test.util.ReflectionTestUtils.setField(
                service, "ids", context.getBean(SnowflakeIdGenerator.class));
        String key = UUID.randomUUID().toString();
        var r = service.submit(buyer, a, key, "测试地址");
        assertEquals("QUEUED", r.getStatus());
        assertEquals(r.getId(), service.submit(buyer, a, key, "测试地址").getId());
        assertEquals(r.getId(), service.result(buyer, r.getId()).getId());
        assertThrows(CommerceException.class, () -> service.result(buyer + 1, r.getId()));
        assertThrows(CommerceException.class, () -> service.submit(buyer, a, key, "另一地址"));
        assertEquals("FAILED", service.submit(buyer, a, UUID.randomUUID().toString(), "测试地址").getStatus());
        assertEquals("FAILED", service.submit(buyer + 1, a, UUID.randomUUID().toString(), "测试地址").getStatus());
        assertEquals(1L, cache().opsForZSet().size(tickets().outboxKey(a)));
        org.mockito.Mockito.verifyNoInteractions(tx, requests, activities);
        assertEquals(0, requestCount(a));
    }

    @Test
    void flash_duplicate_submissions_share_one_receipt_and_one_pending_hold() throws Exception {
        long a = activity(3);
        String key = UUID.randomUUID().toString();
        var rows = parallel(12, i -> flash().submit(buyer, a, key, "测试地址"));
        var ids = new HashSet<Long>();
        for (var row : rows) ids.add(((com.campusdash.entity.flash.FlashRequest) row).getId());
        assertEquals(1, ids.size());
        assertEquals("2", redisStock(a));
        assertEquals(1L, cache().opsForZSet().size(tickets().outboxKey(a)));
        assertEquals(0, requestCount(a));
        assertNotNull(tickets().ticket(ids.iterator().next()));
    }

    @Test
    void flash_concurrency_does_not_oversell_and_repeated_consumption_creates_one_order() throws Exception {
        long a = activity(3);
        var users = new ArrayList<Long>();
        for (int i = 0; i < 20; i++) {
            long u = context.getBean(SnowflakeIdGenerator.class).nextId();
            buyers.add(u);
            users.add(u);
        }
        var rows = parallel(20, i -> flash().submit(users.get(i), a, UUID.randomUUID().toString(), "测试地址"));
        var accepted = rows.stream()
                .map(x -> (com.campusdash.entity.flash.FlashRequest) x)
                .filter(x -> x.getStatus().equals("QUEUED")).toList();
        assertEquals(3, accepted.size());
        assertEquals(0, requestCount(a));
        for (var r : accepted) {
            parallel(4, i -> flash().process(r.getId()));
        }
        assertEquals(3, requestCount(a));
        assertEquals(3, purchaseCount(a));
        assertEquals("0", redisStock(a));
        assertEquals(7, stock(skuA, "available"));
        assertEquals(3, stock(skuA, "reserved"));
        drain(a);
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void concurrent_consumers_can_only_create_one_order_for_the_last_database_unit() throws Exception {
        long a = activity(2);
        long otherBuyer = context.getBean(SnowflakeIdGenerator.class).nextId();
        buyers.add(otherBuyer);
        var first = submit(a);
        var second = flash().submit(otherBuyer, a, UUID.randomUUID().toString(), "测试地址");
        // 两份申请都已经受理，刻意只给 MySQL 留一件，验证最后扣减失败时整单回滚。
        db.update("UPDATE shop_flash_activity SET remaining=1 WHERE id=?", a);
        var processed = parallel(2, i -> flash().process(i == 0 ? first.getId() : second.getId()));
        assertEquals(1, processed.stream().filter(Boolean.TRUE::equals).count());
        assertEquals(0, db.queryForObject("SELECT remaining FROM shop_flash_activity WHERE id=?", Integer.class, a));
        assertEquals(1, purchaseCount(a));
        assertEquals(1, db.queryForObject("SELECT COUNT(*) FROM shop_order WHERE buyer_id IN (?,?)",
                Integer.class, buyer, otherBuyer));
        assertEquals(1, db.queryForObject("SELECT COUNT(*) FROM shop_flash_request WHERE activity_id=? "
                + "AND status='FAILED' AND failure_code='FLASH_SOLD_OUT' AND order_id IS NULL", Integer.class, a));
        drain(a);
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void final_stock_update_rechecks_activity_status_and_rolls_back_the_whole_order() {
        long a = activity(1);
        var request = submit(a);
        var tx = context.getBean(FlashSaleTransactions.class);
        tx.register(request);
        var snapshot = new TransactionTemplate(context.getBean(DataSourceTransactionManager.class));
        snapshot.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);
        var failure = assertThrows(CommerceException.class, () -> snapshot.executeWithoutResult(status -> {
            assertEquals("OPEN", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, a));
            // 普通查询仍会读到 OPEN。单独改变状态，确保最终写入确实检查状态而不仅仅检查余量。
            CompletableFuture.runAsync(() -> db.update("UPDATE shop_flash_activity SET status='CLOSED' WHERE id=?", a)).join();
            tx.fulfill(request.getId());
        }));
        assertEquals("FLASH_SOLD_OUT", failure.code());
        assertEquals(0, purchaseCount(a));
        assertEquals(0, db.queryForObject("SELECT COUNT(*) FROM shop_order WHERE buyer_id=?", Integer.class, buyer));
        assertEquals("QUEUED", db.queryForObject("SELECT status FROM shop_flash_request WHERE id=?", String.class, request.getId()));
        assertEquals(1, db.queryForObject("SELECT remaining FROM shop_flash_activity WHERE id=?", Integer.class, a));
    }

    @Test
    void flash_outbox_delivery_creates_database_records_and_schedules_timeout() {
        long a = activity(1);
        var r = submit(a);
        assertEquals(0, requestCount(a));
        assertTrue(tickets().hasPending(a));
        assertTrue(flash().process(r.getId()));
        assertFalse(flash().process(r.getId()));
        assertEquals(1, requestCount(a));
        assertEquals(1, purchaseCount(a));
        drain(a);
        assertFalse(tickets().hasPending(a));
        assertEquals("SUCCESS", flash().result(buyer, r.getId()).getStatus());
        long orderId = flash().result(buyer, r.getId()).getOrderId();
        Order order = context.getBean(OrderMapper.class).find(orderId, buyer).orElseThrow();
        verifyTimeoutSent(order);
        assertEquals(r.getId(), flash().submit(buyer, a, r.getRequestKey(), r.getAddress()).getId());
    }

    @Test
    void abandoned_delivery_is_reclaimed_and_acked_by_another_consumer() {
        long a = activity(1);
        var request = submit(a);
        var delivered = claimDeliveries(a).getFirst();
        assertEquals(request.getId(), delivered.requestId());
        assertTrue(claimDeliveries(a).isEmpty());
        assertTrue(tickets().hasPending(a));
        assertEquals(0, requestCount(a));
        makeDue(a, delivered.requestId());
        var reclaimed = claimDeliveries(a);
        assertEquals(List.of(delivered), reclaimed);
        flash().consume(a, reclaimed.getFirst());
        assertEquals(1, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
        assertFalse(tickets().readyActivities().contains(Long.toString(a)));
    }

    @Test
    void flash_consumer_continues_existing_queued_request_instead_of_skipping_it() {
        long a = activity(1);
        var r = submit(a);
        context.getBean(com.campusdash.service.flash.FlashSaleTransactions.class).register(r);
        assertEquals(1, requestCount(a));
        assertTrue(flash().process(r.getId()));
        assertEquals(1, purchaseCount(a));
        drain(a);
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void flash_order_transaction_failure_keeps_pending_request_for_redelivery() {
        long a = activity(1);
        var r = submit(a);
        var mapper = context.getBean(com.campusdash.mapper.flash.FlashPurchaseMapper.class);
        var broken = mock(com.campusdash.mapper.flash.FlashPurchaseMapper.class);
        when(broken.insert(any(com.campusdash.entity.flash.FlashPurchase.class)))
                .thenThrow(new IllegalStateException("injected transaction failure"));
        var tx = context.getBean(com.campusdash.service.flash.FlashSaleTransactions.class);
        org.springframework.test.util.ReflectionTestUtils.setField(tx, "purchases", broken);
        try {
            assertThrows(IllegalStateException.class, () -> flash().process(r.getId()));
            assertEquals(0, purchaseCount(a));
            assertEquals(0, db.queryForObject("SELECT COUNT(*) FROM shop_order WHERE buyer_id=?", Integer.class, buyer));
            assertEquals("QUEUED", db.queryForObject("SELECT status FROM shop_flash_request WHERE id=?", String.class, r.getId()));
            assertTrue(tickets().hasPending(a));
            assertEquals("0", redisStock(a));
        } finally {
            org.springframework.test.util.ReflectionTestUtils.setField(tx, "purchases", mapper);
        }
        assertTrue(flash().process(r.getId()));
        assertEquals(1, purchaseCount(a));
    }

    @Test
    void flash_failure_compensation_is_idempotent_and_does_not_release_other_request() {
        long a = activity(1);
        var r = submit(a);
        var denied = flash().submit(buyer, a, UUID.randomUUID().toString(), "测试地址");
        tickets().finish(denied);
        assertEquals("0", redisStock(a));
        assertTrue(tickets().hasPending(a));
        db.update("UPDATE shop_product SET active=FALSE WHERE id=?", prefix);
        flash().process(r.getId());
        flash().process(r.getId());
        flash().maintainActivities();
        assertEquals("FAILED", flash().result(buyer, r.getId()).getStatus());
        assertEquals("1", redisStock(a));
        drain(a);
        assertFalse(tickets().hasPending(a));
        assertEquals(0, purchaseCount(a));
    }

    @Test
    void flash_redelivery_finishes_compensation_after_redis_failure() {
        long a = activity(1);
        var r = submit(a);
        db.update("UPDATE shop_product SET active=FALSE WHERE id=?", prefix);
        var original = tickets();
        var flaky = org.mockito.Mockito.spy(original);
        org.mockito.Mockito.doThrow(new org.springframework.data.redis.RedisConnectionFailureException("injected"))
                .doCallRealMethod().when(flaky).finish(org.mockito.ArgumentMatchers.any());
        org.springframework.test.util.ReflectionTestUtils.setField(flash(), "redis", flaky);
        try {
            assertThrows(org.springframework.data.redis.RedisConnectionFailureException.class, () -> flash().process(r.getId()));
            assertEquals("FAILED", db.queryForObject("SELECT status FROM shop_flash_request WHERE id=?", String.class, r.getId()));
            assertEquals("QUEUED", flash().result(buyer, r.getId()).getStatus());
            assertTrue(tickets().hasPending(a));
            flash().maintainActivities();
            drain(a);
            assertFalse(tickets().hasPending(a));
            assertEquals("FAILED", tickets().ticket(r.getId()).getStatus());
            assertFalse(flash().process(r.getId()));
            assertFalse(flash().process(r.getId()));
            assertTrue(flash().result(buyer, r.getId()).getCompensated());
            assertEquals("1", redisStock(a));
            assertFalse(tickets().hasPending(a));
        } finally {
            org.springframework.test.util.ReflectionTestUtils.setField(flash(), "redis", original);
        }
    }

    @Test
    void crash_after_commit_before_ack_replays_original_order() {
        long a = activity(1);
        var request = submit(a);
        var original = claimDeliveries(a).getFirst();
        assertTrue(flash().process(original.requestId()));
        var order = flash().result(buyer, request.getId()).getOrderId();
        assertTrue(tickets().hasPending(a));
        makeDue(a, original.requestId());
        var replay = claimDeliveries(a).getFirst();
        assertEquals(original, replay);
        flash().consume(a, replay);
        assertEquals(order, flash().result(buyer, request.getId()).getOrderId());
        assertEquals(1, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
    }

    FlashRedisService.FailureEntry isolate(long activity) {
        var record = claimDeliveries(activity).getFirst();
        tickets().forwarded(activity, record);
        assertEquals(1L, cache().opsForZSet().size(tickets().outboxKey(activity)));
        assertTrue(claimDeliveries(activity).isEmpty());
        assertTrue(tickets().hasPending(activity));
        for (int attempt = 1; attempt <= 4; attempt++)
            tickets().noteFailure(activity, record, attempt, "REQUEST", "injected failure");
        assertTrue(tickets().failures(activity, true, "0", 20).entries().isEmpty());
        tickets().receiveDeadLetter(activity, record, 4);
        tickets().receiveDeadLetter(activity, record, 4);
        tickets().forwarded(activity, record); // 迟到的发送回执不能复活已经隔离的轮次。
        assertEquals(1, tickets().failures(activity, true, "0", 20).entries().size());
        assertTrue(tickets().failures(activity, false, "0", 20).entries().isEmpty());
        assertTrue(tickets().hasPending(activity));
        return tickets().failures(activity, true, "0", 20).entries().getFirst();
    }

    @Test
    void failed_sends_back_off_three_times_then_wait_for_review() {
        long activity = activity(1);
        var request = submit(activity);
        String member = Long.toString(request.getId());
        var outbox = tickets();
        var key = outbox.outboxKey(activity);
        FlashRedisService.Delivery oldRound = null;
        FlashRedisService.Claim staleClaim = null;
        for (int attempt = 1; attempt <= 4; attempt++) {
            var claim = outbox.claimBatch(activity).getFirst();
            oldRound = claim.delivery();
            if (staleClaim != null) outbox.forwardingFailed(activity, staleClaim);
            staleClaim = claim;
            long before = System.currentTimeMillis();
            outbox.forwardingFailed(activity, claim);
            outbox.forwardingFailed(activity, claim); // 同一租约的迟到回调不能重复计数
            if (attempt <= 3) {
                long delay = 1000L << (attempt - 1);
                long due = cache().opsForZSet().score(key, member).longValue();
                assertTrue(due >= before + delay - 5 && due <= System.currentTimeMillis() + delay + 5);
                assertTrue(outbox.claimBatch(activity).isEmpty());
                assertEquals(attempt, outbox.failures(activity, false, "0", 20).entries().getFirst().detail().failures());
                makeDue(activity, request.getId());
            }
        }
        assertEquals(Double.POSITIVE_INFINITY, cache().opsForZSet().score(key, member));
        assertTrue(outbox.claimBatch(activity).isEmpty());
        var dead = outbox.failures(activity, true, "0", 20).entries().getFirst();
        assertEquals("BROKER_SEND", dead.detail().category());
        assertEquals(4, dead.detail().failures());
        assertTrue(outbox.review(activity, dead.id(), FlashRedisService.Action.RETRY));
        assertFalse(outbox.review(activity, dead.id(), FlashRedisService.Action.RETRY));
        var fresh = outbox.claimBatch(activity).getFirst().delivery();
        assertNotEquals(oldRound.entryId(), fresh.entryId());
        outbox.forwarded(activity, oldRound);
        outbox.completed(activity, oldRound);
        assertTrue(outbox.outstanding(activity, fresh));
        flash().consume(activity, fresh);
        assertNull(cache().opsForZSet().score(key, member));
        assertEquals(1, purchaseCount(activity));
    }

    @Test
    void existing_stream_and_broker_deliveries_keep_their_original_round_after_upgrade() {
        long activity = activity(2);
        var first = submit(activity);
        var second = flash().submit(buyer + 1, activity, UUID.randomUUID().toString(), "测试地址");
        buyers.add(buyer + 1);
        var outbox = tickets();
        cache().delete(outbox.outboxKey(activity));
        String stream = outbox.prefix() + "stream:orders:" + activity;
        String entry = cache().opsForStream().add(stream, Map.of("requestId", Long.toString(first.getId()))).getValue();
        cache().opsForStream().createGroup(stream, "flash-orders");
        cache().opsForHash().put(outbox.prefix() + "mq:inflight:" + activity, "123-1", second.getId() + "/RETRY");
        outbox.migrateLegacyPending(activity);
        var claims = claimDeliveries(activity);
        assertEquals(List.of(new FlashRedisService.Delivery(entry, first.getId())), claims);
        flash().consume(activity, claims.getFirst());
        flash().consume(activity, new FlashRedisService.Delivery("123-1", second.getId()));
        assertEquals(2, purchaseCount(activity));
        assertFalse(outbox.hasPending(activity));
    }

    @Test
    void broker_retry_snapshots_are_visible_and_late_duplicates_do_not_reopen_completed_work() {
        long a = activity(1);
        var r = submit(a);
        var message = claimDeliveries(a).getFirst();
        tickets().forwarded(a, message);
        tickets().noteFailure(a, message, 2, "INFRASTRUCTURE", "MySQL offline");
        var detail = flash().failures(42, a, false, "0", 20).entries().getFirst().detail();
        assertEquals(r.getId(), Long.parseLong(detail.requestId()));
        assertEquals("MySQL offline", detail.reason());
        assertEquals(2, detail.deliveries());
        flash().consume(a, message);
        tickets().forwarded(a, message);
        tickets().receiveDeadLetter(a, message, 4);
        flash().consume(a, message);
        assertEquals(1, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
        assertTrue(tickets().failures(a, false, "0", 20).entries().isEmpty());
    }

    @Test
    void dead_letter_blocks_close_and_admin_retry_creates_one_order() {
        long a = activity(2);
        var r = submit(a);
        var dead = isolate(a);
        assertEquals(4, dead.detail().failures());
        assertEquals("injected failure", dead.detail().reason());
        assertEquals("1", redisStock(a));
        assertThrows(CommerceException.class, () -> flash().failures(41, a, true, "0", 20));
        assertThrows(CommerceException.class, () -> flash().review(41, a, dead.id(), FlashRedisService.Action.REJECT));
        db.update("UPDATE shop_flash_activity SET ends_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?", a);
        flash().maintainActivities();
        assertEquals("OPEN", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, a));
        assertTrue(flash().review(42, a, dead.id(), FlashRedisService.Action.RETRY));
        assertFalse(flash().review(42, a, dead.id(), FlashRedisService.Action.REJECT));
        assertTrue(tickets().hasPending(a));
        drain(a);
        flash().maintainActivities();
        assertEquals("SUCCESS", flash().result(buyer, r.getId()).getStatus());
        assertEquals(1, purchaseCount(a));
        assertEquals("CLOSED", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, a));
    }

    @Test
    void review_reject_checks_database_before_returning_quota() {
        long a = activity(2);
        var r = submit(a);
        var dead = isolate(a);
        assertTrue(flash().review(42, a, dead.id(), FlashRedisService.Action.REJECT));
        var replay = claimDeliveries(a).getFirst();
        flash().consume(a, replay);
        flash().consume(a, replay);
        assertEquals("MANUAL_REJECTED", flash().result(buyer, r.getId()).getFailureCode());
        assertEquals("2", redisStock(a));
        assertEquals(0, purchaseCount(a));

        var second = submit(a);
        assertTrue(flash().process(second.getId())); // 原消费者已提交，但尚未确认。
        var committed = isolate(a);
        assertTrue(flash().review(42, a, committed.id(), FlashRedisService.Action.REJECT));
        drain(a);
        assertEquals("SUCCESS", flash().result(buyer, second.getId()).getStatus());
        assertEquals("1", redisStock(a));
        assertEquals(1, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void legacy_hold_is_moved_once_to_outbox_even_after_activity_hash_expires() {
        long a = activity(1);
        var r = submit(a);
        cache().delete(tickets().outboxKey(a));
        cache().opsForSet().remove(tickets().prefix() + "outbox:ready", Long.toString(a));
        cache().delete(tickets().key(a));
        String legacy = tickets().prefix() + "pending:" + a;
        cache().opsForZSet().add(legacy, Long.toString(r.getId()), 1);
        assertTrue(tickets().hasPending(a));
        flash().maintainActivities();
        flash().maintainActivities();
        assertFalse(cache().hasKey(legacy));
        var records = claimDeliveries(a);
        assertEquals(1, records.size());
        assertEquals(r.getId(), records.getFirst().requestId());
        flash().consume(a, records.getFirst());
        assertEquals(1, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void older_paused_request_resumes_with_its_original_id() throws Exception {
        long a = activity(1);
        var request = submit(a);
        long id = request.getId();
        context.getBean(com.campusdash.service.flash.FlashSaleTransactions.class).register(request);
        db.update("UPDATE shop_flash_request SET status='NEEDS_REVIEW', failure_code='RESEND_LIMIT' WHERE id=?", id);
        var oldReceipt = (com.fasterxml.jackson.databind.node.ObjectNode)
                new com.fasterxml.jackson.databind.ObjectMapper().readTree(tickets().encode(request));
        oldReceipt.put("status", "NEEDS_REVIEW").put("failureCode", "RESEND_LIMIT").put("resendCount", 3);
        cache().opsForValue().set(tickets().ticketKey(id), oldReceipt.toString());

        context.getBean(CommerceSchema.class).afterPropertiesSet();
        assertEquals("QUEUED", flash().result(buyer, id).getStatus());
        flash().maintainActivities();
        assertTrue(flash().process(id));
        assertEquals("SUCCESS", flash().result(buyer, id).getStatus());
        drain(a);
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void idle_outbox_is_reused_when_a_new_buyer_submits() {
        long a = activity(2);
        submit(a);
        drain(a);
        assertFalse(tickets().readyActivities().contains(Long.toString(a)));
        flash().submit(buyer + 1, a, UUID.randomUUID().toString(), "测试地址");
        buyers.add(buyer + 1);
        assertTrue(tickets().readyActivities().contains(Long.toString(a)));
        assertEquals(-1L, cache().getExpire(tickets().outboxKey(a)));
        drain(a);
        assertEquals(2, purchaseCount(a));
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void flash_success_before_receipt_failure_is_finished_on_redelivery_without_new_order() {
        long a = activity(1);
        var r = submit(a);
        var delivered = claimDeliveries(a).getFirst();
        var original = tickets();
        var broken = org.mockito.Mockito.spy(original);
        org.mockito.Mockito.doThrow(new org.springframework.data.redis.RedisConnectionFailureException("lost receipt"))
                .when(broken).finish(org.mockito.ArgumentMatchers.any());
        org.springframework.test.util.ReflectionTestUtils.setField(flash(), "redis", broken);
        try {
            assertThrows(org.springframework.data.redis.RedisConnectionFailureException.class, () -> flash().consume(a, delivered));
            assertEquals(1, purchaseCount(a));
        } finally {
            org.springframework.test.util.ReflectionTestUtils.setField(flash(), "redis", original);
        }
        assertTrue(tickets().hasPending(a));
        assertTrue(claimDeliveries(a).isEmpty());
        flash().consume(a, delivered); // Broker 重新投递同一条消息
        assertFalse(tickets().hasPending(a));
        assertEquals("SUCCESS", tickets().ticket(r.getId()).getStatus());
        assertFalse(flash().process(r.getId()));
        assertEquals("SUCCESS", flash().result(buyer, r.getId()).getStatus());
        assertEquals(1, purchaseCount(a));
        assertEquals("0", redisStock(a));
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void publication_preheats_once_and_a_too_early_request_can_retry_its_key() throws Exception {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        var body = publication(2);
        flash().maintainActivities();
        assertFalse(tickets().exists(id));
        assertEquals("FORBIDDEN", assertThrows(CommerceException.class,
                () -> flash().publish(41, id, body)).code());
        String key = UUID.randomUUID().toString();
        assertEquals("FLASH_NOT_READY", assertThrows(CommerceException.class,
                () -> flash().submit(buyer, id, key, "测试地址")).code());
        var controller = new com.campusdash.controller.FlashSaleController();
        org.springframework.test.util.ReflectionTestUtils.setField(controller, "flash", flash());
        var mvc = org.springframework.test.web.servlet.setup.MockMvcBuilders
                .standaloneSetup(controller).build();
        mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                        .post("/api/shop/flash-sales/{id}/publish", id)
                        .contentType("application/json")
                        .content(new com.fasterxml.jackson.databind.ObjectMapper().findAndRegisterModules()
                                .writeValueAsBytes(body))
                        .requestAttr(com.campusdash.context.CurrentUser.ATTR, 42L))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers
                        .jsonPath("$.data.status").value("OPEN"));
        long ttl = cache().getExpire(tickets().key(id), TimeUnit.MILLISECONDS);
        long remaining = context.getBean(com.campusdash.mapper.flash.FlashActivityMapper.class)
                .selectById(id).getEndsAt().toEpochMilli() - System.currentTimeMillis();
        assertTrue(ttl > 0 && Math.abs(ttl - remaining) < 2000);
        var r = flash().submit(buyer, id, key, "测试地址");
        assertEquals("QUEUED", r.getStatus());
        flash().publish(42, id, body);
        assertEquals(r.getId(), flash().submit(buyer, id, key, "测试地址").getId());
        assertEquals("1", redisStock(id));
        assertEquals(8, stock(skuA, "available"));
    }

    @Test
    void concurrent_publication_creates_and_allocates_once() throws Exception {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        var body = publication(2);
        var results = parallel(5, i -> flash().publish(42, id, body));
        assertTrue(results.stream().allMatch(com.campusdash.entity.flash.FlashActivity.class::isInstance));
        assertEquals("REQUEST_CONFLICT", assertThrows(CommerceException.class,
                () -> flash().publish(42, id, publication(1))).code());
        assertEquals(8, stock(skuA, "available"));
        assertEquals(2, stock(skuA, "reserved"));
        assertEquals("2", redisStock(id));
    }

    @Test
    void allocation_failure_rolls_back_activity_and_leaves_redis_empty() {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        assertEquals("ALLOCATION_FAILED", assertThrows(CommerceException.class,
                () -> flash().publish(42, id, publication(11))).code());
        assertEquals(0, db.queryForObject("SELECT COUNT(*) FROM shop_flash_activity WHERE id=?", Integer.class, id));
        assertEquals(10, stock(skuA, "available"));
        assertFalse(tickets().exists(id));
        assertEquals("OPEN", flash().publish(42, id, publication(1)).getStatus());
    }

    @Test
    void redis_failure_after_allocation_leaves_activity_ready_to_retry() {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        var body = publication(2);
        var tx = context.getBean(com.campusdash.service.flash.FlashSaleTransactions.class);
        var original = tickets();
        var unavailable = org.mockito.Mockito.spy(original);
        org.mockito.Mockito.doThrow(new org.springframework.data.redis.RedisConnectionFailureException("offline"))
                .when(unavailable).initialize(any(FlashActivity.class));
        org.springframework.test.util.ReflectionTestUtils.setField(tx, "redis", unavailable);
        try {
            assertEquals("FLASH_NOT_READY", assertThrows(CommerceException.class,
                    () -> flash().publish(42, id, body)).code());
            assertEquals("PREPARING", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?",
                    String.class, id));
            assertEquals(8, stock(skuA, "available"));
            assertFalse(original.exists(id));
        } finally {
            org.springframework.test.util.ReflectionTestUtils.setField(tx, "redis", original);
        }
        flash().maintainActivities();
        assertEquals("OPEN", flash().publish(42, id, body).getStatus());
        assertEquals(2, stock(skuA, "reserved"));
        assertEquals("2", redisStock(id));
    }

    @Test
    void interrupted_publication_resumes_and_failed_order_after_expiry_releases_quota() {
        long id = context.getBean(SnowflakeIdGenerator.class).nextId();
        var body = publication(2);
        var tx = context.getBean(com.campusdash.service.flash.FlashSaleTransactions.class);
        tx.createAndAllocate(id, body);
        flash().maintainActivities();
        var r = submit(id);
        db.update("UPDATE shop_flash_activity SET ends_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?", id);
        db.update("UPDATE shop_product SET active=FALSE WHERE id=?", prefix);
        flash().maintainActivities();
        assertFalse(tickets().exists(id));
        assertTrue(tickets().hasPending(id));
        assertFalse(flash().process(r.getId()));
        assertFalse(flash().process(r.getId()));
        assertTrue(flash().result(buyer, r.getId()).getCompensated());
        assertFalse(tickets().exists(id));
        drain(id);
        assertFalse(tickets().hasPending(id));
        flash().maintainActivities();
        assertEquals(10, stock(skuA, "available"));
    }

    @Test
    void flash_activity_maintenance_waits_for_pending_requests_before_closing() {
        long a = activity(2);
        var r = submit(a);
        db.update("UPDATE shop_flash_activity SET ends_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id=?", a);
        flash().maintainActivities();
        assertFalse(tickets().exists(a));
        assertTrue(tickets().hasPending(a));
        assertEquals("OPEN", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, a));
        drain(a);
        flash().maintainActivities();
        assertEquals("CLOSED", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, a));
        assertEquals(9, stock(skuA, "available"));
        assertEquals(1, stock(skuA, "reserved"));
    }

    @Test
    void one_expired_activity_can_close_while_another_retries_its_pending_request() {
        long first = activity(2), second = activity(2);
        var pending = submit(first);
        db.update("UPDATE shop_flash_activity SET ends_at=DATE_SUB(NOW(3),INTERVAL 1 SECOND) WHERE id IN (?,?)",
                first, second);
        flash().maintainActivities();
        flash().maintainActivities();
        assertEquals("OPEN", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, first));
        assertEquals("CLOSED", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, second));
        assertTrue(tickets().hasPending(first));
        assertFalse(tickets().exists(first));
        assertFalse(cache().hasKey(tickets().prefix() + "pending"));
        drain(first);
        flash().maintainActivities();
        assertFalse(tickets().hasPending(first));
        assertEquals("CLOSED", db.queryForObject("SELECT status FROM shop_flash_activity WHERE id=?", String.class, first));
    }

    @Test
    void scan_leaves_open_activity_cache_alone_and_finished_requests_remain_queryable() {
        long a = activity(2);
        var r = submit(a);
        flash().process(r.getId());
        cache().delete(tickets().key(a));
        flash().maintainActivities();
        assertFalse(tickets().exists(a));
        cache().delete(tickets().ticketKey(r.getId()));
        assertEquals("SUCCESS", flash().result(buyer, r.getId()).getStatus());
    }

    @Test
    void flash_consumer_and_overdue_scan_race_creates_one_order_without_releasing_success() throws Exception {
        long a = activity(1);
        var r = submit(a);
        parallel(12, i -> {
            if (i % 2 == 0) flash().maintainActivities();
            else flash().process(r.getId());
            return true;
        });
        assertEquals("SUCCESS", flash().result(buyer, r.getId()).getStatus());
        assertEquals(1, purchaseCount(a));
        assertEquals("0", redisStock(a));
        drain(a);
        assertFalse(tickets().hasPending(a));
    }

    @Test
    void flash_pending_index_wrong_type_fails_before_stock_changes_and_retry_is_safe() {
        long a = activity(1);
        cache().opsForValue().set(tickets().outboxKey(a), "wrong-type");
        assertEquals("RESULT_UNKNOWN", assertThrows(CommerceException.class, () -> submit(a)).code());
        assertEquals("1", redisStock(a));
        assertEquals(0, requestCount(a));
        cache().delete(tickets().outboxKey(a));
        assertEquals("QUEUED", submit(a).getStatus());
    }
}
