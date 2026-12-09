# 已激活 Skill 正文保护

## 需求与行为

已激活 Skill 的完整执行步骤独立于聊天历史保存。主导购进入新的用户轮次后继续保留；工具结果折叠、历史摘要、专家进度摘要均不会用摘要或证据引用替代正文。同名正文在模型输入中只出现一份，本次不拆分 Skill 文件。

## 关键实现

- `graph/state.py` 和 `agents/expert.py` 增加 `active_skills: dict[str, str]`，键为名称，值为成功加载时的完整正文快照。沿用 LangGraph SQLite 检查点，不新建业务数据表。
- `graph/tool_batch.py` 的 `collect_tools` 按原调用顺序收集成功加载结果，一次更新字典，避免多个并发加载相互覆盖；加载失败不改变已有正文。
- `context/skills.py` 统一识别加载结果、构造加载回执和完整正文消息。原始 ToolMessage、证据归档保留原文，仅在模型输入副本中把重复正文变成回执，保持 tool_call_id 配对。
- `graph/history.py` 的 `model_input` 在固定系统规则之后完整注入 `active_skills`。主导购新轮次不清空该状态，正文与模型输入一起参加容量检查和预算预占。
- `context/compaction.py` 跳过 Skill 工具折叠；主图摘要仅获取加载回执。归档原始历史、移除活动消息后，正文仍在独立状态中。
- `context/expert_view.py`、`context/expert_compaction.py` 复用同一机制，删除从已摘要工具批次重新提取正文的旧路径。专家新委派的激活集合为空，中断恢复沿用该任务检查点；不把专家正文传给主导购或其他专家。
- `agents/skills.py` 的目录说明明确：已激活正文直接复用，是否采用仍按当前任务匹配。

## 验证

证据目录：`eval/verification/active-skills-20261115/`。

| 项目 | 结果 |
|---|---|
| 修改前基线 | 173 passed；保留当前工作区 app、tests、README、依赖锁和学习笔记快照 |
| 首轮定向验证 | 24 passed、1 failed；恢复测试的替身模型缺少再次摘要的方法，原始失败保留在 `targeted-tests-1.txt` |
| 完整商城契约回归 | 178 passed；`tests.txt` |
| 最终定向验证 | 25 passed；`targeted-tests-final.txt` |
| 真实模型 | `deepseek-v4.1-flash-1017`，8 次调用（含 2 次真实摘要），主导购激活、跨轮及连接重开、压缩后正文、专家激活均通过；`real-model-1.json` |
| 完整 Java 交易冒烟 | 缺少 `SHOP_SMOKE_USERNAME` / `SHOP_SMOKE_PASSWORD`，未完成登录和下单取消；原始失败保留在 `commerce-console.txt` |

新增覆盖并行加载不同 Skill、重复加载去重、失败加载不覆盖、不同窗口隔离、专家任务隔离、加载后中断恢复、原加载消息归档后正文保留，以及受保护正文超限时拒绝模型请求而不截断正文。

真实模型验证脚本为 `scripts/verify_active_skills.py`，只使用合成用户、合成历史和独立 SQLite 数据目录，不调用真实商品交易接口；不能替代完整 Java 联调。实际发给模型的正文与原 Skill 逐字比对，摘要输入核验不含完整 Skill 正文。

## 使用与恢复

- 服务重启后加载新代码；新版本成功激活的正文随当前会话检查点保存，进程重启可恢复。没有修改实际 `.env`，没有拆分或改写 Skill 文件。
- 按当前版本维护状态结构，不回填旧版检查点：更新前已加载但未写入 `active_skills` 的旧会话，需要重新执行一次 `load_skill`；旧消息与归档仍保留。推荐用新窗口验收新逻辑。
- 已保存正文是加载时快照。文件后续修改不会自动改变已有会话；成功重新加载同名 Skill 时替换该名称的快照。
- 正文持续占用输入额度，当前不自动停用或裁剪。若保护内容和其他必要输入仍超出硬上限，主导购返回容量提示，专家返回已有部分结果。
- 本次基线来自已有未提交工作区。需要回退时，仅参考本次基线恢复列出的文件，不要对整个仓库执行重置。基线不包含真实会话数据库。

## 笔记同步

更新 Agent README、《导购怎样选工具和分工》《怎样找回旧对话和中断的回答》《Agent 导购学习入口》及分工步骤画布。增加从加载、并行汇合、检查点、模型注入到压缩后继续使用的完整链路。

参考：[Agent Skills 客户端实现指南：保护 Skill 内容](https://agentskills.io/client-implementation/adding-skills-support#protect-skill-content-from-context-compaction)。
