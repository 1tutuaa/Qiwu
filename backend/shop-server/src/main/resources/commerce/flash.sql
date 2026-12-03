CREATE TABLE IF NOT EXISTS shop_flash_activity (
 id BIGINT PRIMARY KEY,title VARCHAR(100) NOT NULL,sku_id VARCHAR(40) NOT NULL,price_cents BIGINT NOT NULL,
 stock_total INT NOT NULL,remaining INT NOT NULL,released INT NOT NULL DEFAULT 0,status VARCHAR(16) NOT NULL,
 starts_at DATETIME(3) NOT NULL,ends_at DATETIME(3) NOT NULL,
 CHECK(stock_total>0 AND remaining>=0 AND released>=0 AND remaining+released<=stock_total AND price_cents>0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS shop_flash_request (
 id BIGINT PRIMARY KEY,activity_id BIGINT NOT NULL,buyer_id BIGINT NOT NULL,request_key VARCHAR(80) NOT NULL,
 address VARCHAR(240) NOT NULL,status VARCHAR(16) NOT NULL,order_id BIGINT NULL,failure_code VARCHAR(48) NOT NULL DEFAULT '',
 compensated BOOLEAN NOT NULL DEFAULT FALSE,created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
 UNIQUE KEY uk_flash_request(buyer_id,request_key),KEY idx_flash_recovery(status,updated_at),KEY idx_flash_activity(activity_id,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS shop_flash_purchase (
 activity_id BIGINT NOT NULL,buyer_id BIGINT NOT NULL,request_id BIGINT NOT NULL,order_id BIGINT NOT NULL,
 PRIMARY KEY(activity_id,buyer_id),UNIQUE KEY uk_flash_order(order_id),UNIQUE KEY uk_flash_request_id(request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
