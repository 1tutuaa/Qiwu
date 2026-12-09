# 栖物商城 LangGraph 导购

当前归档版本为 **v0.2.0**。运行方式、验证状态和复现边界见 [版本说明](docs/releases/v0.2.0.md)。

模型根据对话填写商品查询条件，并从已返回的真实 SKU 中选择规格。报价草稿只包含每项的 SKU、数量以及整单收货地址。服务端核验本用户、本会话的 SKU 查询记录，再使用 Java 返回的名称、规格和实际金额生成确认卡。用户点击确认才创建订单。付款由订单页完成。

## 运行与验证

复制 .env.example 为 .env 并填写模型配置，已有文件保留。使用 `uv sync --locked` 安装依赖，`make run` 启动。Windows 对应命令：

```powershell
docker compose -f compose.qdrant.yml up -d
.\.venv\Scripts\python.exe -m uvicorn app.commerce.server:app --host 127.0.0.1 --port 8011
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m scripts.verify_commerce_agent
```

真实模型冒烟依赖本机 Java、Agent 和模型服务，会创建并取消合成待付款订单，逐次保存独立报告到 eval/verification。确定性测试不能替代真实模型与向量效果验收。

冒烟与 HTTP 故障脚本统一使用当前账号密码登录。运行前为专用本机演示账号设置 `SHOP_SMOKE_USERNAME`、`SHOP_SMOKE_PASSWORD` 环境变量，运行后移除；不要在代码、报告或命令参数中写真实密码。可通过 PowerShell 的 `Get-Credential` 安全输入，再从其 UserName 和 GetNetworkCredential().Password 设置这两个变量。不要用正式业务账号执行故障测试。

## 分层

| `app/commerce` 下的入口 | 职责 |
|---|---|
| [api](app/commerce/api) | HTTP 路由、入参和 SSE 编码 |
| [services](app/commerce/services) | 聊天与确认用例。一次对话的执行、恢复、回执补写在 [conversation.py](app/commerce/services/conversation.py) |
| [graph](app/commerce/graph) | 图状态、模型与工具节点、并发分发和按序汇合 |
| [agents](app/commerce/agents) | 搜索专家、交易专家、角色工具权限和专家交付结果 |
| [skills](app/commerce/skills) | 按角色发现和加载 Skill，将已激活正文与加载回执交给模型 |
| [models](app/commerce/models) | 提示词与模型协议 |
| [context](app/commerce/context) | 组装模型输入、折叠旧工具结果和生成历史摘要 |
| [tools](app/commerce/tools/README.md) | 选商品、查资料、办订单、记偏好、翻历史 |
| [integrations](app/commerce/integrations) | Java 业务接口、MCP 协议客户端和 Tavily 服务适配 |
| [catalog](app/commerce/catalog) | 商品目录、筛选与排序，以及商品卡展示编号 |
| [rag](app/commerce/rag) | 商城知识分块、规则版本与品类过滤、关键词与向量结果融合 |
| [persistence](app/commerce/persistence) | SQLite 会话归属、检查点、确认卡、完整证据与运行账本 |
| [governance](app/commerce/governance) | 用户限流、排队、预算、重复查询检测与追踪 |

商品和商城规则共用 [app/infrastructure/retrieval](app/infrastructure/retrieval) 的 BM25、向量编码和 Qdrant 同步。两类查询各自在 [catalog/filters.py](app/commerce/catalog/filters.py) 与 [rag/index.py](app/commerce/rag/index.py) 定义筛选条件。购物袋和导购报价共用的订单明细在 [order_types.py](app/commerce/order_types.py)。

server.py 为入口，bootstrap.py 负责装配，config.py 读取环境配置。当前资料在 knowledge/commerce。

POST /shop-agent/chat/stream 使用 Fetch SSE，支持真实增量 token、工具、商品、来源、确认卡与终态事件。原生 AsyncSqliteSaver 保存图执行状态；业务确认卡、回执、SKU 检索证据独立存储。thread_id 按买家与会话隔离；已成功业务只修复图回执，结果未知时同请求键重试。

商品搜索使用 Python 目录与 BM25/向量 RRF 融合。商品价格、类别、类型、材质和容量作为 Qdrant payload 保存，查询直接传字段条件，不再展开合格 SKU 白名单。BM25 与向量分支共用 ProductFilter 的筛选语义。知识 RAG 仍按品类与 shop-v1 过滤条款。

商品类型只接受显式参数，或查询全文恰好等于目录类型；不按句子中的“糖”“包装”等子串猜类型。商品 RRF 的 BM25 权重为 1，向量权重默认 1.5，可用 `SHOP_PRODUCT_VECTOR_WEIGHT` 调整。选择依据与评测限制见[自然语言商品检索对照](docs/改动记录/2026-11-16/自然语言商品检索对照.md)。

Agent 会话使用本地 SQLite；Config.load() 默认通过 SHOP_QDRANT_URL=http://127.0.0.1:6333 连接独立 Qdrant 服务。首次启动会同步商品和条款、建立商品筛选字段索引；服务不可用时沿用关键词降级并在健康信息中报告原因。SHOP_QDRANT_PREFIX 用于隔离集合，不同语料或环境不要共用前缀。

本机也可使用官方 Windows Qdrant v1.19.2：将 qdrant.exe 放入 data/tools/qdrant-v1.19.2 后运行 scripts/start_qdrant_windows.ps1。Windows 数据保存在 %LOCALAPPDATA%/QiwuQdrant，进程号和日志在 data/qdrant-server。Docker 与 Windows 程序是两种启动选择，不要同时占用 6333。官方发行包见 [Qdrant v1.19.2](https://github.com/qdrant/qdrant/releases/tag/v1.19.2)。

开发测试可设置 SHOP_QDRANT_URL=local，使用嵌入式模式执行相同字段过滤；它不具备独立服务的索引加速能力。小范围检查命令为 python -m scripts.verify_product_filters --output eval/verification/新的目录 --model-smoke，只跑五条查询和一次真实模型搜索，不计算整体准确率。2026-11-16 的验证与限制见[字段过滤改动记录](docs/改动记录/2026-11-16/Qdrant原生商品筛选.md)。

搜索工具核对最高价的金额来源。主导购和专家都按服务端保存的买家本轮原话检查 `maxPriceCents`（港仙），核对失败会返回 `PRICE_SOURCE`。买家原话和主导购分工说明分别传给专家，随检查点保存。

主模型通过 `ask_search_agent` 和 `ask_trade_agent` 调用专家。模型同批给出多个工具时，独立的调用并发执行，结果按模型请求顺序返回；依赖前一步结果的调用分两批完成。同批偏好修改按请求顺序写入。

主导购与搜索专家都能用 `load_skill` 读取同一份[商品对比](skills/compare-products/SKILL.md)，主导购还可以读取[成套选购](skills/shopping-kit/SKILL.md)。服务启动时只索引名称、用途与角色。角色目录和加载工具见 [skills/catalog.py](app/commerce/skills/catalog.py)，加载回执和激活正文见 [skills/activation.py](app/commerce/skills/activation.py)。新增流程时，在文件头的 `metadata.role` 中用逗号列出适用角色。

成功加载的 Skill 正文按名称写入 `active_skills`，随图检查点保存。主导购跨用户轮次保留；每个专家在自己的委派任务内独立保留。`model_input` 每次完整注入一份正文，工具消息只提供加载回执。工具折叠、历史摘要和专家进度摘要都不压缩正文，重复加载按名称去重。正文仍计入输入上限与本轮预算；本版不自动拆分或停用 Skill。专家 `compact` 按工具批次折叠结果，再按需生成进度摘要，摘要和业务模型共享本轮预算。

主图在输入估算达上限的 75% 时先归档旧工具，再按需生成历史摘要。当前及之前两个买家轮次保留原消息，页面按证据引用恢复更早的原始聊天。主导购、专家和摘要共用每轮 12 次调用上限及累计预算；主导购最多 6 步、单个专家最多 4 步。默认累计预算为 200000，单次输入为 45000 个保守估算单位，单次输出最多 1800 token。供应商返回 usage 后按实际用量结算；恢复同一 run_id 时保留已消费预算。

主导购会记住买家明确表达的长期购物习惯。每条偏好按账号、商品范围和维度保存，支持跨会话查看、修改和忘记。每轮开始读取一次，偏好和北京时间作为本轮参考数据放在历史之后。实现与验证见[账号购物偏好](docs/改动记录/2026-11-11/账号购物偏好.md)。

SHOP_JAVA_URL 默认直连交易后端 http://127.0.0.1:8080。导购、专家和语义审核优先使用阿里百炼的 `deepseek-v4.1-flash-1017`，用 `DASHSCOPE_MODEL` 可修改型号。百炼未配置或在输出前明确拒绝计费时，使用已配置的 `LLM_*` 备用线路。新对话的模型消息记录实际提供方和接口返回的模型名。[配置示例](.env.example)

## 可重复的诊断与故障验证

### 可选的用户级 Redis 限流

聊天和恢复入口在鉴权、会话归属校验之后，进入执行队列之前，按 Java 返回的用户 ID 共用额度。默认规则为最近 60 秒最多放行 10 个请求；不同窗口、普通 HTTP 与 SSE 共用计数。模型内部多次调用和专家工具不额外计数。

在已有 `.env` 中配置并重启 Agent：

```dotenv
SHOP_CHAT_RATE_LIMIT_ENABLED=true
SHOP_REDIS_URL=redis://127.0.0.1:6380/0
SHOP_REDIS_TIMEOUT=0.5
SHOP_CHAT_RATE_WINDOW_SECONDS=60
SHOP_CHAT_RATE_LIMIT=10
```

限流默认关闭，关闭时不连接 Redis。本地商城启动脚本使用 Redis 6380；部署时按实际地址修改。启用后 Redis 不可用会返回 503。超额返回 HTTP 429、`CHAT_RATE_LIMITED` 和 `Retry-After`，响应体也包含 `retry_after` 秒数；SSE 建立前就检查。放行后即使排队失败或断连，也保留本次计数；拒绝的请求不续期。历史查询和确认卡点击不占聊天额度。

真实 Redis 验证使用随机测试账号键并逐个清理，不清空数据库：

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_rate_limit --output eval/verification/rate-limit-live-001.json
```

可用 `SHOP_TEST_REDIS_URL` 指定测试 Redis。实现与本次验证见[用户级滑动窗口限流](docs/改动记录/2026-11-15/用户级滑动窗口限流.md)。共享 Redis 只统一了限流额度，当前会话锁和 SQLite 存储仍按单实例运行。

### 可选的 Tavily 外部搜索

在 `.env` 填入 `TAVILY_API_KEY` 并重启，Agent 会通过官方 SDK 连接远程 MCP，发现搜索与正文提取工具。连接地址默认 `https://mcp.tavily.com/mcp/`，密钥通过请求头发送。启动发现结果见 `/shop-agent/health` 的 `external_search`。

主导购和搜索专家可使用 `tavily_search` 与 `tavily_extract`，分别用于公开资料搜索和网页正文核对。每次搜索最多 5 条、提取最多 2 个网址，握手加查询默认限时 15 秒。网页来源随证据保存、专家汇总和页面历史展示。清空密钥并重启可停用。

从一次联网查询读代码，先看模型可调用的 [tools/web_search.py](app/commerce/tools/web_search.py)，再看检查远端参数、整理网页来源的 [integrations/tavily.py](app/commerce/integrations/tavily.py)，最后看执行协议握手、工具发现与调用的 [integrations/mcp.py](app/commerce/integrations/mcp.py)。

填写密钥后可执行下面的真实模型和真实 Tavily 验证，每次指定新的输出文件。

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_tavily --output eval/verification/tavily-live-001.json
```

2026-11-15 的接入和验证边界见[改动记录](docs/改动记录/2026-11-15/Tavily-MCP接入.md)。

### 商城与检索验证

冻结输入位于 eval/commerce-core/v1，包含 19 条商品与 10 条规则检索用例。执行脚本验证输入指纹，并拒绝覆盖已有报告；候选失败返回非零退出码。输出路径每次换新。

```powershell
.\.venv\Scripts\python.exe -m scripts.eval_commerce_core --project . --fixture eval/commerce-core/v1 --output eval/verification/core-candidate-001
.\.venv\Scripts\python.exe -m scripts.verify_commerce_agent --output eval/verification/real-model-001.json
.\.venv\Scripts\python.exe -m scripts.verify_commerce_resilience --output eval/verification/http-resilience-001.json
.\.venv\Scripts\python.exe -m scripts.eval_resume_features --output eval/verification/resume-features-001.json
```

离线评测复用 Globex 的冻结输入与逐例报告思路；目录适配器为合成数据，真实 MySQL 分页另由 CommerceFlowIT 验证。它不是未见留出集，不代表真实模型或向量质量。真实模型脚本走 SSE 和用户确认，故障脚本在 Java 提交后丢弃响应、随后补查原回执，再触发限流，最终取消合成订单并核对库存恢复。

详见[Agent 调用链笔记](../docs/Agent调用链学习笔记.md)与[六项补强验收](../verification/core-20261102/验收报告.md)。

2026-11-06 新增的 8 条真实模型契约场景、原确认流程复测、耗时与用量，以及模型暂不可用的失败记录，统一见 [本轮验收](../verification/resume-features-20261106/验收报告.md)。规则已同步整单余额退款与限量活动；AI 只解释这些规则，具体付款、退款和活动提交由页面完成。

