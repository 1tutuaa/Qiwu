# Agent评测运行说明

评测指标采用Task Success Rate、Tool Call F1、Trajectory Match、Faithfulness、pass^3，并记录耗时与token。指标口径见指标定义.md，业务规则、字段和相关数据在v1冻结场景中。

## 当前版本

2026-11-16 当前代码基线使用真实模型、真实 BGE/Qdrant 和固定业务 HTTP 替身。先复测 A01—A20，每个三次，共 60 次；不将十个受控故障算入模型成功率。完整口径见[当前版本任务基线 v2](当前版本任务基线-v2.md)。业务替身不连接 Java，不能据此证明 Java 事务或库存实现正确。

本轮已完成，见[2026-11-16 结果与复核报告](../results/agent-baseline-20261116-v2/总结.md)。原始自动评分与三条待评分记录的助手补充统计分别保存，不将补充判断冒称人工验收。

```powershell
.\.venv\Scripts\python.exe -m scripts.agent_eval.runner --business-backend frozen --live-only --repetitions 3 --output eval/verification/agent-baseline-20261116-current
```

以下 v1.1 说明对应历史评测数据，保留其输入和报告，不将旧版成绩替代当前版验收。

v1冻结7807个商户SKU、商城规则和30个原始场景。reference_calls.json给出可接受的参考工具路径，terminal_goals.json明确每条预期终点。scenario-clarifications-v1.1.json只澄清A16的指代对象为下方第二张商品卡，原输入和原始运行数据保留。

运行器默认使用v1.1澄清文件。20条真实模型场景各运行3次，10条受控故障场景各运行1次，共70次进入主指标。此前原版A16的3次运行属于歧义诊断，另有3次明确指代补测。所有正式执行共73次，主指标样本仍为70次。

## 运行

在Agent工程根目录执行以下命令，output每次使用新目录。

    .\.venv\Scripts\python.exe -m scripts.agent_eval.runner --repetitions 3 --output eval/verification/my-baseline

少量试跑可用以下命令。

    .\.venv\Scripts\python.exe -m scripts.agent_eval.runner --cases A01,A11,A22 --output eval/verification/my-pilot

配置来自本机.env。两种模式都需要真实模型和本地BGE模型。默认 `--business-backend java` 还需要本机 Java 交易服务及 `SHOP_SMOKE_USERNAME/PASSWORD`、`SHOP_SMOKE_USERNAME_B/PASSWORD_B` 两组演示账号，登录后分别核验用户ID为1001/1002；不再支持仅凭用户ID登录。`--business-backend frozen` 使用每个场景隔离的测试令牌和固定业务数据，无需Java账号。Langfuse配置齐全后记录追踪并写入分数。

评测复制冻结目录，使用SQLite在线备份复制现有本地向量库并重新校验增量索引，不共享生产Qdrant目录锁。每条会话和SQLite状态独立，模型、提示词和生产图逻辑保持原样。每条使用同一演示买家1001和独立会话；A30额外使用1002进行归属检查。每条只操作自己创建的合成卡片/订单并在finally取消、释放预占，不执行付款。

## 采集和评分

scripts/agent_eval/runtime.py在测试作用域记录模型提案、实际工具执行、Java调用、SSE、卡片提交、业务快照和用量。普通工具经原args_schema包装，生产源码不因评测改变。结构化取消意图在模型节点中形成的调用从已提交图消息补采；自动恢复的相同工具调用不当成模型重复提案。

Tool Call F1使用最大一对一匹配，保留重复调用；按reference_calls.json给定的允许路径及参数约束比较。查询允许商品名/类型/偏好组合匹配，SKU/数量/金额按规范化值核对。本指标采用领域约束化参数匹配，非Ragas默认逐字参数匹配。当前F1只统计业务工具提案，排除ask_search_agent、ask_trade_agent和load_skill；委派另按轨迹判断。

轨迹评分检查实际查询成功先于报价、卡片提交先于展示、批准先于交易，以及必需工具动作是否实际成功。独立操作允许调换顺序。当前常规运行不添加等待屏障；只有显式指定 `--parallel-probe` 才启用A18屏障诊断，相关耗时不能当作普通用户延迟。

开放式目标、偏好解释和事实依据由固定提示词、严格JSON schema的模型裁判辅助。每条明确预期终点，缺信息时补问、过期或越权时拒绝可以是成功终点。事实只从助理正文提取，证据使用本次实际交给Agent的工具结果、业务快照和固定系统规则。格式/引用不合法时只允许一次修正，保留两次原文；仍失败记待评分。裁判和被测Agent使用相同已配置模型，结论需人工抽查。裁判用量与被测Agent用量分开记录。

首次评测发现A09的初版程序额外要求没有任何近邻商品，以及裁判把缺地址补问当成失败。校准依据原冻结场景，首版报告保留。review.py可只重评已有执行轨迹，consolidate.py把校准结果与明确指代补测合并，不重复执行Agent。

## 结果

最新基线见 ../results/agent-baseline-20261104-v1.1/总结.md。CSV可逐条比较，report.json保留业务断言、指标分母、来源指纹和Langfuse链接。原始事件、检查点和重评原文保留在eval/verification中，本机完整归档另附SHA256。

默认不报告未标注完整相关商品集合的Recall/NDCG。故障场景和真实模型场景分组，不能把系统防线成绩并入模型自主决策能力。A23只注入Agent卡片过期，Java报价未改写，测试确认请求在Agent侧拦截。
