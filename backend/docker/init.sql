-- 商城钱包和流水基础表；金额单位为分。
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS wallet_account (
  id         BIGINT      NOT NULL,
  owner_id   BIGINT      NOT NULL COMMENT '用户 ID；系统户用固定值',
  owner_type VARCHAR(16) NOT NULL COMMENT 'USER/MERCHANT',
  available  BIGINT      NOT NULL DEFAULT 0 COMMENT '可用余额，单位分',
  frozen     BIGINT      NOT NULL DEFAULT 0 COMMENT '冻结余额，单位分',
  version    BIGINT      NOT NULL DEFAULT 0,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_owner (owner_id, owner_type),
  -- 余额永不为负：即使代码有 bug，数据库也会拒绝
  CONSTRAINT ck_balance CHECK (available >= 0 AND frozen >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='钱包账户（余额快照）';

CREATE TABLE IF NOT EXISTS wallet_ledger (
  id            BIGINT      NOT NULL,
  biz_no        VARCHAR(64) NOT NULL COMMENT '业务幂等号，如 shop-pay:{orderId}',
  account_id    BIGINT      NOT NULL,
  user_id       BIGINT      NOT NULL COMMENT '账户所属者 ID',
  direction     VARCHAR(8)  NOT NULL COMMENT 'DEBIT/CREDIT',
  amount        BIGINT      NOT NULL COMMENT '单位分，恒为正',
  balance_after BIGINT      NOT NULL COMMENT '记账后余额，对账追溯用',
  ref_type      VARCHAR(24) NOT NULL,
  ref_id        BIGINT      NOT NULL,
  created_at    DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  -- 幂等：同一业务同一账户同一方向只能记一次
  UNIQUE KEY uk_biz_direction (biz_no, account_id, direction),
  KEY idx_account_time (account_id, created_at),
  KEY idx_ref (ref_type, ref_id), KEY idx_ledger_order (ref_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='资金流水（事实来源，复式记账）';

