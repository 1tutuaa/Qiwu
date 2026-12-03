# 栖物商城（Qiwu Mall）—— 高并发交易秒杀底座 + LangGraph 多 Agent 智能导购

> **Java 21 / Spring Boot 3.5 / Spring Cloud Gateway / MySQL 8.0 / Redis 7.4 (Lua) / RocketMQ 5.3.1** + **Python / FastAPI (SSE) / LangGraph / Qdrant / SQLite / MCP / Skill** + **React / TypeScript**

栖物商城是一个**双栈协同**的家居电商平台。用户既可以通过前端直接浏览商品、下单结算、参与高并发限量秒杀，也可以通过流式智能导购进行多轮自然语言找品、对比参数、复用跨会话偏好与确认下单。

**核心架构原则**：**Java 后端是价格、库存、订单与资金的唯一事实来源（Single Source of Truth）**；Python Agent 负责语义检索、记忆治理与确认卡准备，物理上不拥有直接下单/扣款/改价权限，所有交易写操作必须经用户点击确认卡后由 Java 事务与幂等机制裁决。

---

## 系统全景架构

```mermaid
flowchart TB
    Browser["Browser (React + TypeScript)"] --> Nginx["Nginx (:5174)"]

    Nginx -- "/api/**, /ws/**" --> GW["shop-gateway (:8090)<br/>路径清洗 / 双信号量隔离 / 本地令牌桶(1000/s, 容3000)"]
    Nginx -- "/shop-agent/**" --> AgentAPI["FastAPI + SSE (:8011)<br/>JWT透传 / 用户级滑动窗口(60s/10次) / 会话锁"]

    GW --> Server["shop-server (:8080)<br/>HS256 JWT滑动续签 / 买家滑动窗口(1s/5次)<br/>热点缓存 / 普通交易 / 秒杀受理(零DB)"]
    AgentAPI -- "Bearer JWT 调报价/订单/取消" --> GW

    subgraph JavaStack["Java 高并发交易与异步调度底座"]
        Server --> Redis["Redis 7.4 (:6380)<br/>热点缓存 / 限流 / 秒杀Lua预扣 / ZSet发件箱 / 死信待办"]
        Server --> MySQL["MySQL 8.0 (:3307, READ-COMMITTED)<br/>三态库存 / 复式流水 / 联合主键限购 / 函数索引对账"]
        Server -- "afterCommit 延迟消息" --> RMQ["RocketMQ 5.3.1<br/>shop-payment-timeout / shop-flash-build / %DLQ%"]
        Worker["shop-worker (后台调度与消费)<br/>超时关单 / ZSet发件箱转发 / 秒杀建单+原生DLQ / 01:00对账"] --> Redis
        Worker --> RMQ
        Worker --> MySQL
    end

    subgraph AgentStack["Python LangGraph 多 Agent 导购引擎"]
        AgentAPI --> Graph["LangGraph 主导购 + 搜索/交易子专家<br/>Send 并行委派 / 分层压缩回查 / Harness 预算与熔断"]
        Graph --> RAG["混合 RAG (7,807 SKU + 规则库)<br/>BM25 + 本地 BGE ONNX + Qdrant 原生过滤 + qwen3-rerank"]
        Graph --> SQLite["SQLite 双库<br/>sessions.sqlite3 (10张业务治理表)<br/>checkpoints.sqlite3 (AsyncSqliteSaver)"]
        Graph --> Ext["百炼 DeepSeek / Tavily MCP / Langfuse 追踪"]
    end
```

---

## 仓库目录结构

| 目录 | 说明 | 子模块文档 |
|---|---|---|
| [`backend/`](backend/) | Java 21 多模块交易与秒杀服务（`shop-common` / `shop-gateway` / `shop-server` / `shop-worker` + Docker 编排） | [backend/README.md](backend/README.md) |
| [`agent/`](agent/) | Python LangGraph 多 Agent 智能导购（RAG、记忆、上下文压缩、Harness、MCP/Skill、单测与冻结评测集） | [agent/README.md](agent/README.md) |
| [`frontend/`](frontend/) | React + TypeScript 商城与流式导购前端 + Nginx 反向代理配置 | [frontend/README.md](frontend/README.md) |
| [`scripts/`](scripts/) | RocketMQ 路由/消费组初始化与商品目录导入脚本 | — |

---

## 核心工程亮点与源码快速导航

### 一、Java 交易与秒杀后端（[`backend/`](backend/)）

| 亮点模块 | 核心设计 | 关键源码直达 |
|---|---|---|
| **双层限流与入口保护** | 网关本地令牌桶（1000/s、容量 3000 承接合法突发）+ 恢复查询独立信号量 `Semaphore(20)` + 业务层 Redis ZSet 滑动窗口（1s/5次、被拒不写、Fail-Close 503） | [`LocalTokenBucket.java`](backend/shop-gateway/src/main/java/com/campusdash/gateway/LocalTokenBucket.java) · [`EntryProtectionFilter.java`](backend/shop-gateway/src/main/java/com/campusdash/gateway/EntryProtectionFilter.java) · [`buyer-rate-limit.lua`](backend/shop-server/src/main/resources/lua/buyer-rate-limit.lua) |
| **热点缓存治理** | 逻辑过期（60~90s 随机）+ 物理随机过期（300~360s）+ 空值缓存（15s）+ 进程内 Singleflight 异步重建；SKU 变更递增 `trade_version`、`afterCommit` 删缓存并挂在途二次清理 | [`ProductDetailCache.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/ProductDetailCache.java) · [`CatalogService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/CatalogService.java) |
| **普通交易强一致闭环** | 5 分钟报价冻结 `trade_version`、`quoteId` 幂等下单、按 SKU 升序防死锁条件预占、`afterCommit` 发 RocketMQ 定时关单 + 5s 扫表互斥释放、钱包 ID 升序加锁双边复式付款/退款 | [`OrderService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/OrderService.java) · [`PaymentService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/PaymentService.java) · [`OrderCloseService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/OrderCloseService.java) · [`RefundService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/RefundService.java) |
| **高并发秒杀与死信兜底** | 抢购入口零 DB 走 Lua 原子限购预扣并写 Redis ZSet 发件箱 → 50ms 领取 + 60s 租约令牌 + 1/2/4s 指数退避 → 消费建单推迟活动行锁至尾端条件 UPDATE + 原生 `%DLQ%` 独立消费组 + `round` 轮次隔离 + `/audit` 余量核对 | [`flash-admit.lua`](backend/shop-server/src/main/resources/lua/flash-admit.lua) · [`flash-outbox-claim.lua`](backend/shop-server/src/main/resources/lua/flash-outbox-claim.lua) · [`FlashOutboxForwarder.java`](backend/shop-worker/src/main/java/com/campusdash/worker/FlashOutboxForwarder.java) · [`FlashMqConsumers.java`](backend/shop-worker/src/main/java/com/campusdash/worker/FlashMqConsumers.java) · [`FlashSaleTransactions.java`](backend/shop-server/src/main/java/com/campusdash/service/flash/FlashSaleTransactions.java) |
| **夜间版本乐观锁对账** | 每天 01:00 基于 MySQL 8 函数索引游标分批 500 单（先子查询再 `LEFT JOIN` 防 1:N 截断）核四态双边流水，批量 `(id, version) IN` 乐观锁写回防并发冲突 | [`OrderReconciliationJob.java`](backend/shop-worker/src/main/java/com/campusdash/worker/OrderReconciliationJob.java) · [`OrderReconciliationService.java`](backend/shop-server/src/main/java/com/campusdash/service/commerce/OrderReconciliationService.java) · [`OrderReconciliationMapper.xml`](backend/shop-server/src/main/resources/mapper/commerce/OrderReconciliationMapper.xml) |

### 二、Python LangGraph 智能导购 Agent（[`agent/`](agent/)）

| 亮点模块 | 核心设计 | 关键源码直达 |
|---|---|---|
| **多 Agent 编排与并行委派** | Tool-as-Subagent 拆分为主导购 + 搜索/交易子专家；LangGraph 原生 `Send` 动态并发扇出、按原序归位统一编号；透传原始 `buyer_text` 防失真，正则拦截未核实 SKU；集成 Skill 渐进披露与 Tavily MCP（Streamable HTTP） | [`builder.py`](agent/app/commerce/graph/builder.py) · [`tool_batch.py`](agent/app/commerce/graph/tool_batch.py) · [`expert.py`](agent/app/commerce/agents/expert.py) · [`results.py`](agent/app/commerce/agents/results.py) · [`mcp.py`](agent/app/commerce/integrations/mcp.py) · [`skills.py`](agent/app/commerce/agents/skills.py) |
| **分层上下文压缩与按需回查** | 6k 预投影落盘 `tool_evidence` → 75% 触发 L1 零 LLM 折叠旧工具 → L2 五字段结构化摘要（逐字引文 + 零编造 SKU 强校验），`AIMessage` 注入保 KV-Cache 前缀；两级 SQLite `json_each` 精确回查与单轮边界展开 | [`compaction.py`](agent/app/commerce/context/compaction.py) · [`expert_compaction.py`](agent/app/commerce/context/expert_compaction.py) · [`history_lookup.py`](agent/app/commerce/persistence/history_lookup.py) · [`evidence.py`](agent/app/commerce/tools/evidence.py) |
| **跨会话长期记忆与防干扰** | SQLite 确定性单槽表（单账号上限 24）+ `preference_calls` 去重防重放覆写；代码级分句原话核验防断章取义/代买误存；代码级 `check_memory_material` 拦截长期材质偏好误入硬筛选 | [`preferences.py`](agent/app/commerce/persistence/preferences.py) · [`preference_source.py`](agent/app/commerce/tools/preference_source.py) · [`tool_node.py`](agent/app/commerce/graph/tool_node.py) |
| **混合 RAG 与精排优化** | 7,807 SKU 增量同步（`uuid5 + text_sha256`）+ 本地 ONNX int8 `bge-small-zh-v1.5` + Qdrant 7 原生 Payload 索引过滤 + BM25（保留型号 + 中日韩 2-gram）与向量加权 RRF（`1:1.5, k=60`）+ 百炼 `qwen3-rerank` 契约校验 | [`search.py`](agent/app/commerce/catalog/search.py) · [`filters.py`](agent/app/commerce/catalog/filters.py) · [`rerank.py`](agent/app/commerce/catalog/rerank.py) · [`bm25.py`](agent/app/infrastructure/retrieval/bm25.py) · [`sync.py`](agent/app/commerce/rag/sync.py) |
| **Harness 治理与确认卡下单** | 结构化错误自修复、3/6 规范指纹循环熔断、跨中断恢复共享预算账本（12 次 / 20 万 Token，禁 SDK 隐式重试）、`cancellation.py` 防假取消守卫、确认卡 `PENDING→RETRY→DONE` 先查后下对接 Java `quoteId` 幂等、Langfuse 递归脱敏追踪 | [`loop.py`](agent/app/commerce/governance/loop.py) · [`runs.py`](agent/app/commerce/persistence/runs.py) · [`cancellation.py`](agent/app/commerce/graph/cancellation.py) · [`actions.py`](agent/app/commerce/services/actions.py) · [`tracing.py`](agent/app/commerce/governance/tracing.py) |

---

## 压测与离线评测实证数据

> 所有评测均基于真实模型 / 真实中间件与冻结测试集执行（数据集与脚本位于 [`agent/eval/`](agent/eval/) 与 [`agent/scripts/`](agent/scripts/)）。

| 评测维度 | 测试条件与数据集 | 关键实测指标 |
|---|---|---|
| **秒杀受理与建单吞吐** | 单机同部（Gateway 256M / Server 384M / Worker 384M，各限 4 vCPU） | 放开令牌桶前置受理 **1,750 QPS 稳定 100% 通过**（14 万请求，P99 127~192ms），**~2,000 QPS 达单机拐点**，售罄洪峰混合吞吐 **2,367.5 QPS**；活动行锁后置优化后，持续异步建单中位数 **473.21 单/秒**（优化前单场 ~120 单/秒），订单/购买/库存全量对账差异为 0 |
| **混合 RAG 商品检索** | 7,807 SKU；`natural-v1` 30 道验证题 + `exact-v1` 24 道型号/规格/品牌专项题 | `natural-v1`（30 题）：BM25 `nDCG@5=0.5864`（Hit@5 `66.7%`）→ 混合 RRF 1:1.5 `0.7257`（**+23.8%**，Hit@5 `93.3%`）→ 混合+`qwen3-rerank` **`0.8096`**（相对 BM25 **+38.1%**，相对纯向量 `0.7863` **+3.0%**）；`exact-v1`（24 题）：混合 `0.9178` 相对纯向量 `0.8166` **+12.4%**；Qdrant `MatchAny` 改原生 Payload 索引后查询延迟由 **5,070ms 降至 13~64ms** |
| **长期记忆跨会话复用** | `preference-memory/v1`：16 组命中题 × 3 + 8 组独立防误用题 × 3（348 次真实调用） | 跨会话偏好命中率 **`46/48 = 95.83%`**（核验落库 + 空历史新窗口真实搜索传参）；独立防误用检查 **`22/24 = 91.67%`** |
| **上下文分层压缩** | `context-compression/benchmark-v1`：12 组 × 3 检查点 × 3 重复（439 次真实调用） | 首次回答直接输入减少 **`54.18%`**（长工具场景 **`-66.32%`**）；计入摘要/重试/回查开销后的可比配对样本**累计净输入减少 `22.98%`（约 23%）**（早期 6 组长对话小试净降 `32.14%`） |
| **Agent 任务基线 & 故障恢复** | 20 场景 × 3 基线 + 96 条故障注入对照 + 72 条单因素 & 8 条脚本边界验证 | 任务基线完成率 **`55/60 = 91.67%`**（`pass^3 = 90%`）；持续失败场景受控退出 **`100%`**（零编造商品/零误报），确定性循环压力下将 6 次步数耗尽提前熔断至第 3 次 |

---

## 快速启动

### 1. 启动基础设施（MySQL / Redis / RocketMQ / Qdrant）
```bash
# 1) 启动 MySQL 8.0 (:3307)、Redis 7.4 (:6380)、RocketMQ 5.3.1 (:9876 / :8081)
cd backend/docker
export SPRING_DATASOURCE_PASSWORD=your_local_password
docker compose up -d
bash init-mq.sh

# 2) 启动 Qdrant (:6333)
cd ../../agent
docker compose -f compose.qdrant.yml up -d
```

### 2. 启动 Java 交易服务（Gateway + Server + Worker）
```bash
cd backend
cp .env.example .env  # 按需配置环境变量
mvn -DskipTests package
# 分别运行 shop-server (:8080)、shop-gateway (:8090)、shop-worker
```

### 3. 启动 Python 智能导购 Agent
```bash
cd agent
cp .env.example .env  # 填入百炼/LLM API Key（可选配置 Tavily MCP / Langfuse）
uv sync --locked
uv run uvicorn app.commerce.server:app --host 127.0.0.1 --port 8011
```

### 4. 启动前端（React + Vite）
```bash
cd frontend
npm install
npm run dev
```

### 5. 运行自动化测试与密钥安全检查
```bash
# Java 单元测试
mvn -f backend/pom.xml test

# Python Agent 测试
cd agent && uv run pytest tests -q

# 密钥泄露静态扫描
python backend/scripts/check-secrets.py
```
