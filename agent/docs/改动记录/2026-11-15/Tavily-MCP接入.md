# Tavily MCP 接入

主导购和搜索专家通过 Tavily 官方远程 MCP 搜索公开资料、读取网页正文。网页来源进入现有工具证据、专家交付和历史展示流程，前端来源卡片可打开网页原文。

## 实现

- `integrations/mcp.py` 使用官方 Python SDK，连接池由应用生命周期管理。发现与调用分别打开独立协议会话，并在同一异步任务内结束，支持并行请求和取消。
- `tools/tavily.py` 从远端目录筛选两项能力，保留远端真实名称与参数 schema。本地工具只开放 query 和 urls，其他参数由代码设置。搜索最多 5 条，正文提取最多两个链接。
- Config 读取 `TAVILY_API_KEY`、`TAVILY_MCP_URL`、`TAVILY_TIMEOUT`。未填密钥时停用；目录发现失败时健康接口报告错误。密钥仅放在 Authorization 请求头。
- `services/chat.py` 的普通请求、流式请求与恢复流程使用同一工具注册入口。搜索专家开放外部工具，交易专家使用现有业务工具集合。
- 网页转换为现有 evidence 结构，保留链接、标题、正文、获取时间和可选用量。较长正文保存后再投影，支持分页回查。长网页的重复查询判定先回读原证据，忽略获取时间与用量变化。
- 提示词规定联网时机、型号核对、来源引用和专家分工。商品对比 Skill 补充资料不足时的联网步骤。前端补充网页链接，并提供其原有展示依赖的 versions 数组。

## 验证

原始报告在 [本次验证目录](../../../eval/verification/tavily-mcp-20261115/)。修改前 156 项测试通过。

新增测试使用真实 MCP SDK 和本地 HTTP 协议替身，覆盖初始化、目录发现、并行调用、限流后恢复、超时后恢复、缺少凭据、无效结果、普通 HTTP 与 SSE、专家来源交付、长网页证据回查和重复查询停止。首次 HTTP 测试因测试会话名短于现有八字符要求而返回 422，修正测试输入后通过，保留 focused-initial.txt 与复测报告。

完整回归 162 项通过，结果见 tests-complete.txt。前端 3 项测试通过，TypeScript 检查及生产构建通过。依赖锁校验通过，使用 mcp 1.30.0。

真实模型配合本地合成 MCP 响应执行了普通查价、主导购搜索、点名搜索专家和正文提取。首次模型自行抢先执行点名专家的查询，调整联网规则与点名分工优先级后四项复测通过。初次、复测和后续确认结果分别保存在 model-protocol.json、model-protocol-retest.json、model-protocol-final.json。

本次按用户约定稍后配置 Tavily 密钥，真实 Tavily 外部服务验收尚未完成，live.json 记录缺少 TAVILY_API_KEY。标准商城冒烟因缺少 SHOP_SMOKE_USERNAME 未运行到下单环节，记录在 commerce-console.txt。真实模型加合成协议响应的结果只验证模型选择和项目集成路径。

## 启用与恢复

填写 Tavily API Key 后重启 Agent，检查 `/shop-agent/health` 的 external_search 状态，再运行 `python -m scripts.verify_tavily --output eval/verification/tavily-live-001.json`。输出文件需使用新名称，保留独立结果。

清空密钥并重启可停用外部工具。撤回整个接入时，一并恢复工具注册、角色白名单、配置生命周期、联网提示词、前端来源链接与依赖锁。本次无数据库结构迁移。

学习笔记同步到《导购怎样通过MCP联网查资料》，并维护学习入口、工具分工笔记和分步画布。
