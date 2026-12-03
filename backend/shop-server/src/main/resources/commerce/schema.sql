-- 商城商品、报价、订单与库存表。部署环境可预执行本脚本。
CREATE TABLE IF NOT EXISTS shop_category (
 code VARCHAR(30) PRIMARY KEY, display_name VARCHAR(100) NOT NULL, sort_order INT NOT NULL DEFAULT 1000
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_product (
 id VARCHAR(40) PRIMARY KEY, title VARCHAR(100) NOT NULL, category VARCHAR(30) NOT NULL,
 description TEXT NOT NULL, active BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_sku (
 id VARCHAR(40) PRIMARY KEY, product_id VARCHAR(40) NOT NULL, specification VARCHAR(100) NOT NULL,
 price_cents BIGINT NOT NULL, active BOOLEAN NOT NULL DEFAULT TRUE,
 material VARCHAR(30) NOT NULL DEFAULT '', capacity_ml INT NULL,
 available INT NOT NULL DEFAULT 0, reserved INT NOT NULL DEFAULT 0, sold INT NOT NULL DEFAULT 0,
 version BIGINT NOT NULL DEFAULT 0, trade_version BIGINT NOT NULL DEFAULT 0,
 CHECK(available >= 0 AND reserved >= 0 AND sold >= 0),
 CHECK(price_cents > 0), KEY idx_product(product_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_quote (
 id VARCHAR(40) PRIMARY KEY, buyer_id BIGINT NOT NULL, address VARCHAR(240) NOT NULL,
 items_json TEXT NOT NULL, total_cents BIGINT NOT NULL,
 expires_at DATETIME(3) NOT NULL, order_id BIGINT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_order (
 id BIGINT PRIMARY KEY, buyer_id BIGINT NOT NULL, status VARCHAR(24) NOT NULL,
 address VARCHAR(240) NOT NULL, total_cents BIGINT NOT NULL, created_at DATETIME(3) NOT NULL,
 expires_at DATETIME(3) NOT NULL, paid_at DATETIME(3) NULL, close_reason VARCHAR(40) NOT NULL DEFAULT '',
 version BIGINT NOT NULL DEFAULT 0, last_reconciled_version BIGINT NULL,
 KEY idx_buyer(buyer_id,id), KEY idx_expiry(status,expires_at),
 KEY idx_reconcile_pending ((last_reconciled_version IS NULL OR last_reconciled_version <> version), id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_order_item (
 order_id BIGINT NOT NULL, sku_id VARCHAR(40) NOT NULL, product_id VARCHAR(40) NOT NULL,
 title VARCHAR(100) NOT NULL, specification VARCHAR(100) NOT NULL, price_cents BIGINT NOT NULL,
 quantity INT NOT NULL, reservation_status VARCHAR(16) NOT NULL DEFAULT 'HELD',
 PRIMARY KEY(order_id,sku_id), CHECK(quantity > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_order_event (
 id BIGINT AUTO_INCREMENT PRIMARY KEY, order_id BIGINT NOT NULL, from_status VARCHAR(24) NOT NULL,
 to_status VARCHAR(24) NOT NULL, reason VARCHAR(40) NOT NULL,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3), KEY idx_order(order_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO wallet_account(id,owner_id,owner_type,available,frozen,version) VALUES (3,-3,'MERCHANT',0,0,0);
