# 栖物商城 Java 交易服务

## 工程结构

- `shop-server`：Spring Boot 交易服务；日常学习与运行入口。
- `shop-common`：金额、ID、响应与异常等公共类型。
- `shop-worker`：超时关闭、抢购补发和活动维护。
- `shop-gateway`：统一路由、并发保护和秒杀本地令牌桶。

`shop-server` 内部使用 `controller`、`service`、`mapper`、`entity`、`dto`、`config`、`interceptor`、`context`、`exception` 等包。数据库访问使用 MyBatis-Plus：普通 CRUD 使用 `BaseMapper`，单表条件查询、状态更新和库存/余额增减使用 `QueryWrapper`、`LambdaQueryWrapper`、`UpdateWrapper`；钱包流水分页使用 `selectPage`。行锁、联表搜索、关联结果映射的 SQL 定义在 `src/main/resources/mapper` 的 XML 中。业务事务定义在 Service。Spring Bean 使用 `@Autowired` 字段注入，配置值使用 `@Value`；数据类型单独保存在 entity 和 dto 包。

Mapper 接口通过 `@Mapper` 注册；自定义 SQL 参数使用 `@Param`，由 `MyBatisPlusConfiguration` 为 Server 和 Worker 统一装配。`MoneyTypeHandler`、`TimestampMillisTypeHandler`、`LineListTypeHandler` 分别处理整数分、毫秒时间戳和报价商品 JSON。联合主键表通过完整条件的 Wrapper 操作；订单事件由 MySQL 自增 ID，其他业务 ID 继续使用雪花算法。启动建表及历史列迁移仍由 CommerceSchema 执行。

登录流程：前端提交用户名和密码 → AuthController → AccountService → UserMapper 查询 shop_user → BCrypt 校验密码 → JwtAuthService 签发短期 JWT。POST /api/auth/register 创建账号及零余额钱包，POST /api/auth/logout 结束客户端登录；请求与响应类型位于 dto/auth。

登录返回 token、userId。JWT 默认有效 15 分钟，HTTP 与 WebSocket 在本地校验签名、签发方、有效期和买家身份。生产启动前设置 DASH_JWT_SECRET（32 字节随机密钥的 Base64），所有 Server 实例共用同一密钥。local/test/bench 可使用进程内临时密钥；重启后需重新登录。Redis 旧会话迁移时也需重新登录。退出由客户端清除 JWT，其他副本到期失效。游客可用 GET /api/shop/products/{skuId} 查看详情，报价、下单、编辑商品均需鉴权。

入口 `/api/shop`，商品和订单使用 `shop_*` 表，使用认证、Snowflake、Money、钱包原子更新、双边流水与 RocketMQ 延迟消息。

主链为 CommerceController → Service → Mapper。商品查询进入 CatalogService，报价进入 QuoteService，下单进入 OrderService，订单查询进入 OrderQueryService。付款进入 PaymentService；取消和超时进入 OrderCloseService。

| API | 作用 |
|---|---|
| GET /api/shop/products | query、category、maxPriceCents 搜索，最多 100 个候选 |
| GET /api/shop/products/{skuId} | SKU 展示快照（Redis 缓存，缺失时查 MySQL） |
| PUT /api/shop/products/{skuId} | SKU 编辑，需要登录为 SHOP_CATALOG_EDITOR_USER_ID 指定账号。提交 priceCents（正整数分）、specification 和 active；价格或规格变化时交易版本加一，提交后删除 Redis 详情缓存 |
| POST /api/shop/quotes | items、address 生成 5 分钟报价，保存各 SKU 的交易版本，不预占 |
| POST /api/shop/orders | 只传 quoteId；重复提交返回原订单 |
| GET /api/shop/orders | 当前买家最近 50 单 |
| GET /api/shop/orders/{id} 及 /timeline | 详情和轨迹，校验归属 |
| POST /api/shop/orders/{id}/pay | 演示余额付款 |
| POST /api/shop/orders/{id}/cancel | 取消待付款订单 |
| POST /api/shop/orders/{id}/refund | 已付款整单余额退款，重复请求返回原订单 |
| GET /api/shop/reconciliation/orders | 使用 from、to 按北京时间筛选创建的订单（含起不含止）；仅 SHOP_RECONCILIATION_USER_ID 指定账号可查。见[订单对账笔记](../栖物商城学习笔记/后端开发/订单与资金流水对账.md) |
| GET /api/shop/flash-sales | 限量活动列表 |
| POST /api/shop/flash-sales/{id}/requests | 网关每秒补 1000 个令牌、容量 3000；登录后每个买家每滚动 1 秒限 5 次，通过后执行库存预扣 |
| GET /api/shop/flash-sales/requests/{id} | 当前买家查询申请结果 |
| GET /api/shop/flash-sales/{id}/audit | 活动 Redis/数据库余量核对，返回聚合结果 |

Worker 每天北京时间 01:00 核对今天零点以前创建、尚未核对通过的订单版本。每批 500 单，差异见 Worker 日志；手动对账接口仍按时间范围全查。

普通下单在一个事务中绑定报价的请求键和订单号、预占 SKU 库存、写入订单、明细和轨迹。事务提交后，普通订单和抢购订单都按 expires_at 直接发送延迟消息。库存按 SKU 顺序条件更新，失败全部回滚。默认付款期限配置为 shop.payment-timeout-seconds=900。CommerceTimeoutConsumer 和每 5 秒执行的 CommerceTimeoutScan 调用同一个关闭服务，只有成功改变状态的一方释放库存。

退款入口为 RefundService；订单行锁、双方钱包统一顺序加锁、余额反向变动、两条 COMMERCE_REFUND 流水、已售库存归还及状态在一个事务中提交。

发布接口 `POST /api/shop/flash-sales/{id}/publish` 接收活动名称、SKU、以分计价的活动价、名额和起止时间。发布方使用新的正整数活动 ID，重试复用同一 ID 和相同参数。需要登录为 `SHOP_FLASH_PUBLISHER_USER_ID` 指定的用户。请求体示例：

```json
{"title":"周末牛奶抢购","skuId":"HK-FLASH-DEMO","priceCents":100,"stockTotal":5,"startsAt":"2026-12-01T10:00:00+08:00","endsAt":"2026-12-01T11:00:00+08:00"}
```

使用时把时间换成实际活动窗口。创建活动和从 SKU 划拨名额在同一个数据库事务中完成；失败回滚。提交后立即预热 Redis 并设定到期时间，就绪返回 `OPEN`。预热中断时，`PREPARING` 可由原请求重试或维护任务继续处理。

local 环境 `shop.flash.demo-enabled=true` 幂等补种演示活动；正式环境默认不自动补种。建表脚本为 commerce/flash.sql，演示数据为 commerce/flash-demo.sql。取消/退款归还普通库存，不重置该场活动限购名额。

秒杀入口用同一段 Lua 预扣库存、保存申请，将申请号写入本场 ZSet 发件箱。成员是申请号，分数是下次允许转发的毫秒时间戳。FlashOutboxForwarder 原子领取到期申请，设置 60 秒租约并发送到 shop-flash-build。进程中断后可重新领取，迟到的失败回调按租约令牌去重。发送结果不明时默认间隔 1、2、4 秒重试，基础间隔由 shop.flash.outbox-retry-base-ms 配置。首次发送和三次重试均失败时，原子登记 BROKER_SEND 人工待办并停止自动转发。

收到 Broker 回执或建单消费者已经收到消息时，发件箱分数置为 +inf，申请号保留。MySQL 建单或确定业务失败、完成补偿并写回终态后，消费者删除该申请号。人工待办处理沿用同一申请号，新一轮消息带独立轮次，旧回调不会移除新一轮申请。

建单消费者组 shop-flash-build-worker 按原申请号幂等建单、回写回执，成功后确认消费。系统异常返回 RECONSUME_LATER，首次失败后由 Broker 最多重投 3 次。已确定的业务拒绝（如库存不足）在幂等补偿完成后正常确认。重试耗尽，RocketMQ 把原消息投进 %DLQ%shop-flash-build-worker；独立组 shop-flash-review-worker 订阅这个原生主题，将死信登记为 Redis 人工待办后才确认。登记失败会保留消费进度。管理 API 读取人工待办；重复交接或旧轮次迟到均不会重新打开已处理记录。

部署使用 Redis 6.2+（项目 7.4）、RocketMQ 5.3.1。Worker 通过 dash.mq.endpoints 连接 gRPC Proxy 发消息，原生消费组通过 shop.flash.nameserver（默认读取 NAMESRV_ADDR，再默认 127.0.0.1:9876）连接 NameServer，须能访问其发布的 Broker 地址。升级时先停旧 Worker、更新入口服务，运行项目根目录 scripts/initialize-mq.ps1（容器环境运行 docker/init-mq.sh），再启动新版。维护任务分批接管旧 Stream 待发送项和旧 MQ 在途记录，原人工待办继续通过同一接口处理。活动结束后等发件箱、MQ 在途、人工待办、旧索引及数据库排队记录全部清空，再归还余量。

### 秒杀异常查询与人工处理

管理接口使用活动发布账号（SHOP_FLASH_PUBLISHER_USER_ID）的登录令牌。已登录的管理员可直接按活动 ID 查 Redis，即使 MySQL 暂时离线也能查看异常。下面的路径均位于 /api/shop/flash-sales/{活动ID} 下。

| 方法与路径 | 用途 |
|---|---|
| GET /pending-failures | 已有处理异常、等待转发或 MQ 重投的申请，包含最近一次失败时间、原因和次数。 |
| GET /dead-letters | 发送重试耗尽或消费进入 RocketMQ 死信后的人工待办，按登记时间倒序显示。 |
| POST /dead-letters/{死信记录ID}/RETRY | 原申请号重新入队。若此前未完成的是人工拒绝，则继续该操作。 |
| POST /dead-letters/{死信记录ID}/REJECT | 交给 Worker 核对 MySQL。只将仍排队的申请标记为人工拒绝并按所有权归还名额；已成功的订单只补回执。 |

两个 GET 均支持 cursor 和 limit（默认 20，最大 100）。从 cursor=0 开始，下一页传回响应中的 nextCursor，值为 0 表示结束。pending-failures 使用 HSCAN，limit 是扫描提示，记录随重领或完成而变化。POST 使用列表项的 id，返回 queued=true 表示已排入处理队列，重复处理同一条已移出的死信返回 false。

pending-failures 保留最近一次转发或消费异常和原因。建单消费者记录 Broker 轮次（首次为 1）。长时间数据库故障同样服从 Broker 重试上限。无法解析的死信按 Broker 消息 ID 登记在活动 0 的 pending-failures，供人工查原始消息。人工重试或拒绝沿用原申请号，通过发件箱生成新一轮 MQ 消息。每个阶段都只对自己的轮次收尾，是否建单或退库存由 MySQL 终态决定。

超时关单仍使用 RocketMQ 的 DELAY 主题 shop-payment-timeout。测试见 CommerceFlowIT 和 FlashMqConsumersTest。

本机 Java 21 编译：`mvn -DskipTests package`。商城测试：`mvn -pl shop-server -am -Dtest=CommerceFlowIT -Dsurefire.failIfNoSpecifiedTests=false test`。数据库配置详见 CommerceFlowIT 的 SHOP_TEST 环境变量，指向本机演示或隔离测试库；该测试只清理自身唯一标记数据。集成测试应指向隔离测试库，避免与运行中的后台任务相互干扰。

## IDEA 本机调试

刷新 Maven 工程后，可直接选择“栖物商城后端”运行配置。打开整个商城目录时使用根目录 `.run`，单独打开 backend 时使用 `backend/.run`；两种打开方式均已配置 Java 21、shop-server 模块、local,idea 环境与 JAR manifest。

日常学习建议先双击根目录 `start-idea.cmd`，它启动数据库、Redis、MQ、Worker、网关、Agent 和 Nginx；然后在 IDEA 启动上面的后端配置。页面和 Agent 共用 `5174 → 8090 → 18080` 链路，不会另外启动 8080 交易实例。IDEA 未启动时配套脚本会显示等待提示。IDEA 后端启动日志中的主键基本类型/联合主键提示属于 MyBatis-Plus 映射警告，需与实际启动异常区分。

本机 MySQL（3307）、Redis（6380）和 RocketMQ Proxy（8081）运行后，在 IDEA 创建 Application 配置：

- 主类：`com.campusdash.CampusDashApplication`；模块类路径：`shop-server`；JDK：21。
- 工作目录：`backend`；缩短命令行：`JAR manifest`。
- 程序实参：`--spring.profiles.active=local,idea`。
- 数据库密码：从 `%LOCALAPPDATA%/CampusDash/config/idea-datasource.yaml` 加载，该文件保存在本机项目目录外；也可用环境变量 `SPRING_DATASOURCE_PASSWORD` 覆盖。

`application.yaml` 提供公共配置，`application-local.yaml` 允许本机临时签名密钥，`application-idea.yaml` 提供调试实例的端口 18080、雪花节点编号 3 和数据库连接，并导入本机私有密码配置。配置按 `local,idea` 的顺序覆盖。修改调试实例连接或端口时编辑 `application-idea.yaml`。

启动后访问 `http://127.0.0.1:18080/api/health`，返回 `status=UP` 表示后端已启动。调试请求发送到 18080；该实例使用现有演示数据。

商城页面由 Nginx 提供，地址为 `http://127.0.0.1:5174/`，默认通过 8090 网关访问交易后端。本机调试时运行根目录 `start-frontend.cmd -BackendPort 18080`，页面的 HTTP 和 WebSocket 请求会直接进入 IDEA 实例；再次运行 `start-frontend.cmd` 恢复源 Nginx 配置中的后端地址。交易后端的 `idea` 配置已允许 5174 页面来源。Agent 继续使用自身的 Java 连接配置。

commerce/schema.sql 在本机启动时幂等建表与补种，不覆盖现有余额和库存；正式部署应使用版本化迁移。包名为 com.campusdash，数据保存在 campus_dash。详见[Java 调用链笔记](../docs/Java调用链学习笔记.md)。

