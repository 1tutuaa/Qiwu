# 栖物商城 LangGraph 多 Agent 智能导购（`agent/`）

基于 **Python + FastAPI (SSE) + LangGraph + Qdrant + 本地 BGE ONNX + 百炼 qwen3-rerank + SQLite 双库 + MCP + Skill + Langfuse** 构建的多轮电商智能导购系统，对接 Java 交易底座完成找品、对比、偏好推荐与确认卡下单。

## 分层目录

| `app/commerce/` 子目录 | 核心职责 |
|---|---|
| `api/` | FastAPI 路由、Pydantic 强校验、`event_stream` SSE 编码与 `CancelScope(shield=True)` 断连清理 |
| `services/` | 会话编排、确认卡状态机（`PENDING → RETRY → DONE/FAILED`）、购物袋与导购共享确认卡、会话列表 |
| `graph/` | LangGraph 主图构建、`Send` 动态并行扇出与按序汇合、`cancellation.py` 取消意图守卫、历史组装 |
| `agents/` | 搜索子专家与交易子专家子图编译、权限白名单、结果聚合与未核实 SKU 正则拦截、Skill 渐进披露 |
| `context/` | 主图与专家两层上下文压缩（L1 零 LLM 折叠 + L2 五字段逐字引文/SKU 强核验摘要） |
| `catalog/` | 7,807 SKU 商品检索、双路同源 `ProductFilter`、`qwen3-rerank` 精排适配器、统一商品编号 `displayIndex` |
| `rag/` | 本地 ONNX `bge-small-zh-v1.5` 编码器、Qdrant 原生 Payload 索引增量同步、规则文档稳定锚点切块 |
| `governance/` | Redis 用户级滑动窗口限流、并发排队准入、3/6 规范指纹循环熔断、预算估算、Langfuse 脱敏追踪 |
| `persistence/` | SQLite 双库（`sessions.sqlite3` 10 张业务治理表 + `checkpoints.sqlite3` `AsyncSqliteSaver`）与历史精确回查 |
| `tools/` & `integrations/` | 业务工具集、价格来源/偏好分句原话校验、Java 网关固定契约客户端、Tavily Streamable HTTP MCP 客户端 |

## 核心架构特性

- **安全交易边界**：模型仅拥有只读准备工具（`prepare_order` / `prepare_cart_order` / `prepare_cancel`），落盘确认卡并经用户点击按钮后，由后端持用户 JWT 先查 `/order-requests/{quoteId}` 再按 `quoteId` 幂等落单；付款与退款限定在订单页触发。
- **多 Agent 弹性委派**：主导购按需并行委派 `ask_search_agent` / `ask_trade_agent`，子专家维护私有上下文与独立工具权限，服务端透传原始 `buyer_text` 防转述失真。
- **上下文压缩与回查**：工具结果 >6000 字预投影落盘 `tool_evidence`；>3 轮且输入达上限 75% 时先零成本折叠旧工具，仍超限再生成五字段核验摘要（`AIMessage` 注入保持 KV-Cache 稳定前缀），支持 `search_history` / `read_tool_evidence` 按需回查原文。
- **跨会话长期记忆**：`shopping_preferences(owner, scope, attribute, value)` 单槽持久化（上限 24），分句原话强校验防误存，代码级 `check_memory_material` 拦截长期材质偏好误入硬筛选。
- **混合 RAG + 精排**：BM25（保留完整型号 + 中日韩 2-gram）与 Qdrant 原生字段过滤向量路按 `1:1.5` 加权 RRF 融合，叠加百炼 `qwen3-rerank` 精排与失败无缝回退。
- **Harness 工程与离线评测**：共享跨恢复预算账本（12 次调用 / 20 万 Token，禁 SDK 隐式重试）、3/6 循环熔断、Langfuse 递归脱敏；[`eval/`](eval/) 与 [`scripts/`](scripts/) 内置冻结的商品检索、上下文压缩、长期记忆、Harness 故障恢复与任务基线评测体系。

## 快速运行与测试

```bash
# 1. 启动 Qdrant
docker compose -f compose.qdrant.yml up -d

# 2. 配置环境变量并安装依赖
cp .env.example .env
uv sync --locked

# 3. 启动 FastAPI 服务 (:8011)
uv run uvicorn app.commerce.server:app --host 127.0.0.1 --port 8011

# 4. 运行自动化测试
uv run pytest tests -q
```
