# 栖物商城 Java 交易与秒杀后端（`backend/`）

基于 **Java 21 + Spring Boot 3.5.8 + Spring Cloud Gateway (WebFlux) + MyBatis-Plus 3.5.18 + MySQL 8.0 + Redis 7.4 + RocketMQ 5.3.1** 构建的高并发电商交易底座。

## 模块结构

| 模块 | 端口 | 核心职责 |
|---|---|---|
| `shop-common` | Library | `Money`（整数分）、`SnowflakeIdGenerator`（时钟回拨快失败）、`Result`、`BizException`、`ErrorCode` |
| `shop-gateway` | `8090` | 路径安全清洗、防伪造头剥离、全局与恢复查询双信号量隔离、秒杀本地令牌桶（`1000/s`，容量 `3000`） |
| `shop-server` | `8080` | 认证鉴权（HS256 短期 JWT + `X-Renewed-Token` 滑动续签）、买家 Redis 滑动窗口限流、商品缓存、报价/下单/支付/取消/退款、秒杀零 DB 受理与死信核查接口 |
| `shop-worker` | 无 Web 端口 | RocketMQ 超时关单消费 + 5s 扫表兜底、ZSet 发件箱转发、秒杀建单消费 + 原生 `%DLQ%` 死信接管、活动预热/关场维护、每日 01:00 订单资金对账 |

## 核心交易与治理链路

1. **双层限流**：`EntryProtectionFilter` 本地令牌桶承接突发 → `AuthInterceptor` 本地 JWT 验签 → `CommerceAdmissionInterceptor` 执行 `lua/buyer-rate-limit.lua`（每买家 1s 最多 5 次，被拒不写 ZSet，Redis 异常 Fail-Close 返回 503）。
2. **热点缓存治理**：`ProductDetailCache` 采用逻辑过期（60~90s 随机）+ 物理过期（300~360s 随机）+ 空值缓存（15s）+ 进程内 Singleflight 异步重建；编辑 SKU 递增 `trade_version` 并在 `afterCommit` 删除缓存（挂在途刷新二次清理）。
3. **普通购物闭环**：5 分钟报价冻结 `trade_version` → `quoteId` 幂等下单、按 `skuId` 升序条件预占库存、`afterCommit` 发 RocketMQ 5.x 定时关单（900s）→ 钱包 ID 升序加锁复式记账付款/整单退款 → 手动取消/MQ 延迟消费/5s 扫表经 `OrderCloseService` 互斥释放库存。
4. **限量秒杀削峰**：发布划拨预热 → 抢购入口零 DB 执行 `flash-admit.lua` 原子校验限购/预扣/写 ZSet 发件箱 → `FlashOutboxForwarder` 50ms 领取（60s 租约令牌 + 1/2/4s 指数退避）发往 `shop-flash-build` → `FlashMqConsumers`（Remoting 客户端）无锁读活动+尾端条件更新扣库存建单，失败 3 次进原生 `%DLQ%shop-flash-build-worker` 由独立组 `shop-flash-review-worker` 登记人工待办，人工 `RETRY`/`REJECT` 通过 `round` 轮次隔离防旧消息干扰。
5. **夜间定时对账**：`OrderReconciliationJob` 每日 01:00 经 MySQL 8 函数索引 `idx_reconcile_pending` 按主键游标每批 500 单核对支付/退款双边流水，使用 `(id, version) IN` 乐观锁批量写回 `last_reconciled_version`。

## 主要 API 列表

| 接口 | 说明 |
|---|---|
| `POST /api/auth/register` / `login` / `logout` | 注册（同步建零余额钱包）、BCrypt 登录签发短期 JWT、登出 |
| `GET /api/shop/product-search` | 条件过滤 + 主键游标分页（`id > after LIMIT size+1`） |
| `GET /api/shop/products/{skuId}` | 单品详情（`@GuestRead` 允许游客，走 `ProductDetailCache`） |
| `PUT /api/shop/products/{skuId}` | 管理员编辑 SKU（价格/规格变更时 `trade_version + 1`） |
| `POST /api/shop/quotes` / `POST /api/shop/orders` | 5 分钟报价快照 / 按 `quoteId` 幂等下单预占 |
| `POST /api/shop/orders/{id}/pay` / `cancel` / `refund` | 余额付款 / 取消待付款单 / 已付款整单退款 |
| `POST /api/shop/flash-sales/{id}/publish` | 管理员发布限量活动、划拨库存并预热 Redis |
| `POST /api/shop/flash-sales/{id}/requests` | 秒杀抢购受理（双层限流 + Lua 原子预扣 + 发件箱） |
| `GET /api/shop/flash-sales/{id}/audit` | 只读核对活动 Redis 与数据库余量一致性 |
| `GET /api/shop/flash-sales/{id}/dead-letters` / `POST .../{RETRY\|REJECT}` | 秒杀人工待办死信查询与轮次重投/拒绝 |
| `GET /api/shop/reconciliation/orders` | 管理员按时间区间手动触发全量对账报告 |

## 构建与运行

```bash
# 1. 启动中间件并初始化 RocketMQ 主题与消费组
cd docker
export SPRING_DATASOURCE_PASSWORD=your_password
docker compose up -d
bash init-mq.sh

# 2. 编译打包与单测
cd ..
mvn -DskipTests package
mvn test
```

> 敏感环境变量模板见 [`.env.example`](.env.example)，提交前可运行 `python scripts/check-secrets.py` 进行密钥静态扫描。
