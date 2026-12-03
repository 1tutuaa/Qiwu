package com.campusdash.config;

import org.springframework.beans.factory.InitializingBean;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

import javax.sql.DataSource;

/** 本机学习用的增量建表器。只创建商城表并补缺失样例，已有数据不重置。 */
@Component("commerceSchema")
public class CommerceSchema implements InitializingBean {

    @Autowired private DataSource dataSource;

    @Override
    public void afterPropertiesSet() {
        var populator =
                new ResourceDatabasePopulator(
                        new ClassPathResource("core/schema.sql"),
                        new ClassPathResource("commerce/schema.sql"),
                        new ClassPathResource("commerce/flash.sql"));
        populator.setSqlScriptEncoding("UTF-8");
        populator.execute(dataSource);
        migrateCommerceTables();
        var catalog = new ResourceDatabasePopulator(new ClassPathResource("commerce/pricewatch.sql"));
        catalog.setSqlScriptEncoding("UTF-8");
        catalog.execute(dataSource);
    }

    /** Server 和 Worker 都可能启动建表器。MySQL 的命名锁跨 DDL 提交仍然有效。 */
    private void migrateCommerceTables() {
        try (var connection = dataSource.getConnection()) {
            var db = new JdbcTemplate(new SingleConnectionDataSource(connection, true));
            var acquired = db.queryForObject(
                    "SELECT GET_LOCK('qiwu_migrate_order_item_reservations', 60)", Integer.class);
            if (!Integer.valueOf(1).equals(acquired))
                throw new IllegalStateException("等待商城表迁移超时");
            try {
                mergeSkuStock(db);
                mergeSkuAttributes(db);
                if (db.queryForObject("""
                        SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                        AND table_name='shop_sku' AND column_name='trade_version'
                        """, Integer.class) == 0) {
                    db.execute("ALTER TABLE shop_sku ADD trade_version BIGINT NOT NULL DEFAULT 0");
                }
                mergeReservations(db);
                mergeQuoteReceipts(db);
                addReconciliationVersion(db);
                // 旧版暂停的申请仍在本场 pending 中，恢复排队后由 Worker 续发。
                db.update("UPDATE shop_flash_request SET status='QUEUED', failure_code='' WHERE status='NEEDS_REVIEW'");
            } finally {
                db.queryForObject("SELECT RELEASE_LOCK('qiwu_migrate_order_item_reservations')", Integer.class);
            }
        } catch (java.sql.SQLException ex) {
            throw new IllegalStateException("无法迁移商城表", ex);
        }
    }

    /** 旧订单从未核对过，新增列自然为 NULL；保留原来的业务版本，首次夜查会选中它们。 */
    private void addReconciliationVersion(JdbcTemplate db) {
        int columns = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_order' AND column_name='last_reconciled_version'
                """, Integer.class);
        if (columns == 0) {
            db.execute("""
                    ALTER TABLE shop_order ADD last_reconciled_version BIGINT NULL,
                    ADD INDEX idx_reconcile_pending
                      ((last_reconciled_version IS NULL OR last_reconciled_version <> version), id, created_at)
                    """);
        }
        int indexes = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.statistics WHERE table_schema=DATABASE()
                AND table_name='wallet_ledger' AND index_name='idx_ledger_order'
                """, Integer.class);
        if (indexes == 0) db.execute("ALTER TABLE wallet_ledger ADD INDEX idx_ledger_order (ref_id)");
    }

    /** 在导入目录种子之前复制真实库存。MySQL 8 的单条 ALTER 一次加入四列和非负约束。 */
    private void mergeSkuStock(JdbcTemplate db) {
        boolean legacy = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema=DATABASE() AND table_name='shop_stock'
                """, Integer.class) > 0;
        int columns = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_sku' AND column_name IN ('available','reserved','sold','version')
                """, Integer.class);
        if (!legacy) {
            if (columns != 4) throw new IllegalStateException("SKU 库存列不完整，缺少可供迁移的旧库存表");
            return;
        }
        int unpaired = db.queryForObject("""
                SELECT EXISTS(SELECT 1 FROM shop_stock i LEFT JOIN shop_sku s ON s.id=i.sku_id WHERE s.id IS NULL)
                    OR EXISTS(SELECT 1 FROM shop_sku s LEFT JOIN shop_stock i ON i.sku_id=s.id WHERE i.sku_id IS NULL)
                """, Integer.class);
        if (unpaired != 0) throw new IllegalStateException("库存与 SKU 未一一对应，已保留 shop_stock");
        if (columns == 0) {
            db.execute("""
                    ALTER TABLE shop_sku ADD available INT NOT NULL DEFAULT 0, ADD reserved INT NOT NULL DEFAULT 0,
                    ADD sold INT NOT NULL DEFAULT 0, ADD version BIGINT NOT NULL DEFAULT 0,
                    ADD CHECK (available >= 0 AND reserved >= 0 AND sold >= 0)
                    """);
        } else if (columns != 4) {
            throw new IllegalStateException("SKU 库存列不完整，已保留 shop_stock");
        }
        db.update("""
                UPDATE shop_sku s JOIN shop_stock i ON i.sku_id=s.id
                SET s.available=i.available,s.reserved=i.reserved,s.sold=i.sold,s.version=i.version
                """);
        int mismatch = db.queryForObject("""
                SELECT EXISTS(SELECT 1 FROM shop_stock i LEFT JOIN shop_sku s ON s.id=i.sku_id
                WHERE s.id IS NULL OR s.available<>i.available OR s.reserved<>i.reserved
                OR s.sold<>i.sold OR s.version<>i.version)
                """, Integer.class);
        if (mismatch != 0) throw new IllegalStateException("SKU 库存迁移校验失败，已保留 shop_stock");
        db.execute("DROP TABLE shop_stock");
    }

    /** 属性是可选的；没有旧属性行的 SKU 直接使用空材质和 NULL 容量。 */
    private void mergeSkuAttributes(JdbcTemplate db) {
        boolean legacy = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema=DATABASE() AND table_name='shop_sku_attribute'
                """, Integer.class) > 0;
        int columns = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_sku' AND column_name IN ('material','capacity_ml')
                """, Integer.class);
        if (columns == 0) {
            db.execute("""
                    ALTER TABLE shop_sku ADD material VARCHAR(30) NOT NULL DEFAULT '', ADD capacity_ml INT NULL
                    """);
        } else if (columns != 2) {
            throw new IllegalStateException("SKU 属性列不完整，无法迁移材质和容量");
        }
        if (!legacy) return;

        db.update("""
                UPDATE shop_sku s JOIN shop_sku_attribute a ON a.sku_id=s.id
                SET s.material=a.material,s.capacity_ml=a.capacity_ml
                """);
        int mismatch = db.queryForObject("""
                SELECT EXISTS(SELECT 1 FROM shop_sku_attribute a LEFT JOIN shop_sku s ON s.id=a.sku_id
                WHERE s.id IS NULL OR BINARY s.material<>BINARY a.material OR NOT (s.capacity_ml <=> a.capacity_ml))
                """, Integer.class);
        if (mismatch != 0) throw new IllegalStateException("SKU 属性缺少对应规格或复制结果不一致，已保留旧属性表");
        db.execute("DROP TABLE shop_sku_attribute");
    }

    private void mergeReservations(JdbcTemplate db) {
        boolean legacy = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema=DATABASE() AND table_name='shop_reservation'
                """, Integer.class) > 0;
        boolean hasStatus = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_order_item' AND column_name='reservation_status'
                """, Integer.class) > 0;
        if (!legacy) {
            if (!hasStatus) throw new IllegalStateException("缺少旧库存预占表，无法迁移订单明细");
            return;
        }

        // 两张表原来共享复合主键。数量或归属对不上时保留原表，避免丢弃历史记录。
        int mismatched = db.queryForObject("""
                SELECT EXISTS(SELECT 1 FROM shop_reservation r LEFT JOIN shop_order_item i
                    USING(order_id,sku_id) WHERE i.order_id IS NULL OR i.quantity<>r.quantity)
                    OR EXISTS(SELECT 1 FROM shop_order_item i LEFT JOIN shop_reservation r
                    USING(order_id,sku_id) WHERE r.order_id IS NULL)
                """, Integer.class);
        if (mismatched != 0) throw new IllegalStateException("订单明细与旧预占表的数量或归属不一致，已保留原表");
        if (!hasStatus)
            db.execute("ALTER TABLE shop_order_item ADD reservation_status VARCHAR(16) NULL");
        db.update("""
                UPDATE shop_order_item i JOIN shop_reservation r USING(order_id,sku_id)
                SET i.reservation_status=r.status
                """);
        db.execute("ALTER TABLE shop_order_item MODIFY reservation_status VARCHAR(16) NOT NULL DEFAULT 'HELD'");
        int uncopied = db.queryForObject("""
                SELECT COUNT(*) FROM shop_reservation r LEFT JOIN shop_order_item i USING(order_id,sku_id)
                WHERE i.order_id IS NULL OR i.quantity<>r.quantity OR BINARY i.reservation_status<>BINARY r.status
                """, Integer.class);
        if (uncopied != 0) throw new IllegalStateException("旧预占状态校验失败，已保留原表");
        db.execute("DROP TABLE shop_reservation");
    }

    private void mergeQuoteReceipts(JdbcTemplate db) {
        int hasKey = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_quote' AND column_name='request_key'
                """, Integer.class);
        int oldTable = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE()
                AND table_name='shop_order_request'
                """, Integer.class);
        if (oldTable != 0) {
            int conflicts = db.queryForObject("""
                    SELECT EXISTS(SELECT 1 FROM shop_order_request GROUP BY buyer_id,quote_id HAVING COUNT(*)>1)
                    OR EXISTS(SELECT 1 FROM shop_order_request r LEFT JOIN shop_quote q
                        ON q.id=r.quote_id AND q.buyer_id=r.buyer_id
                        WHERE q.id IS NULL OR NOT (q.order_id <=> r.order_id))
                    """, Integer.class);
            if (conflicts != 0) throw new IllegalStateException("历史回执与报价无法一一对应，已保留原请求表");
            db.execute("DROP TABLE shop_order_request");
        }
        if (hasKey != 0) {
            int hasIndex = db.queryForObject("""
                    SELECT COUNT(*) FROM information_schema.statistics WHERE table_schema=DATABASE()
                    AND table_name='shop_quote' AND index_name='uq_quote_buyer_request'
                    """, Integer.class);
            db.execute("ALTER TABLE shop_quote " + (hasIndex > 0 ? "DROP INDEX uq_quote_buyer_request, " : "")
                    + "DROP COLUMN request_key");
        }
        int hasSnapshotHash = db.queryForObject("""
                SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()
                AND table_name='shop_quote' AND column_name='snapshot_hash'
                """, Integer.class);
        if (hasSnapshotHash != 0) db.execute("ALTER TABLE shop_quote DROP COLUMN snapshot_hash");
    }
}
