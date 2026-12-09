# Agent评测运行器与首轮基线

日期：2026-11-04。当前分支：`feat/langfuse-tracing`。本次未修改 Agent 提示词以提高分数，未推送开发分支，`v0.2.0` 标签保持原提交。

## 实现

- `scripts/agent_eval/runtime.py` 记录模型提出的工具调用、实际工具执行、Java 请求、SSE、业务快照及检查点。准备、正式运行、验证与清理分阶段记录，测试订单在结束时清理。
- `scenarios.py` 执行冻结的 30 个场景；真实模型场景重复三次，受控故障场景分别执行一次。
- `scoring.py` 分开评分任务完成和执行过程，工具调用按名称及参数做一对一最大匹配，重复调用不会被去重。`judge.py` 对回答事实性等开放项提供辅助评分，校验返回格式和证据引用。
- `runner.py` 保存源码、锁定依赖、数据和配置指纹；`review.py` 根据原始证据重新评分；`consolidate.py` 生成汇总及带 `baseline_v1_1` 后缀的 Langfuse 分数。
- 参考工具调用、预期结束条件和场景澄清分别保存在 `eval/agent-scenarios/reference_calls.json`、`terminal_goals.json`、`scenario-clarifications-v1.1.json`。冻结的 v1 数据没有覆盖。

## 本轮结果

正式主表为 70 次：20 个真实模型场景各三次，10 个受控场景各一次。另保留 A16 原歧义输入的三次诊断记录，合计正式 Agent 执行 73 次。前置试跑独立保留。

| 真实模型指标 | 结果 |
|---|---:|
| Task Success Rate | 57/60，95.0% |
| Trajectory Match | 56/60，93.3% |
| Tool Call F1 | 0.884 |
| Faithfulness | 0.981，模型裁判辅助估计 |
| pass^3 | 19/20，95.0% |
| 完成耗时 P50 / P95 | 4.422 / 11.485 秒 |

真实模型正式阶段输入 850610 token、输出 25403 token，裁判和准备阶段另计。10 个受控场景的任务与过程均通过；没有观察到重复下单、越权确认或 Agent 主动付款。清理记录未发现错误。

需要优先处理两个问题：A04 有一次把“20 港元左右”变成硬上限 2500 分；A16 明确指定“下方第二张商品卡”后三次仍选错 SKU，正文与卡片排序的指代关联存在问题。错误报价未获批准，没有创建错误订单。

## 校准和限制

初版评分把正确补问当成未完成，对 A09 额外要求不返回近邻，还存在裁判引用不合规。已按场景结束条件校准评分并保留初版结果。A16 单独澄清指代后重新运行三次，旧运行未覆盖。汇总文件记录每次评分和执行来源。

这些是小规模固定场景的诊断结果。工具 F1 使用项目定义的参数归一化规则；开放项裁判与被测 Agent 使用同一配置模型，尚未独立人工全量标注。未统计缺少完整相关性标注的 Recall/NDCG。受控故障不能代表模型自主选择路径的稳定性；A23 只验证 Agent 侧过期卡拦截，未修改 Java 报价有效期。未进行负载测试。

## 验证与归档

- 回归测试 91 项通过：`eval/verification/agent-evaluator-final-regression-20261104.txt`。
- 真实服务购物冒烟通过：搜索、RAG、SSE、报价、确认、重复确认、查询、取消。证据为 `eval/verification/agent-evaluator-final-smoke-20261104.txt` 及同名 JSON。
- 最后评分范围调整后，评分器 6 项测试再次通过；Git 差异空白检查通过。
- 可阅读结果：`eval/results/agent-baseline-20261104-v1.1/总结.md`、`报告.md`、`metrics.csv`、`report.json`。Langfuse 确认已存在主表全部 70 个任务分数，按 `baseline_v1_1` 后缀区分中间评分。
- 原始轨迹、检查点和评分保留在 `eval/verification/agent-baseline-20261104-1/`、`agent-baseline-reviewed-20261104-1/`、`agent-decision-review-20261104-1/`、`agent-card-reference-20261104-1/`。
- 本机归档：`eval/verification/agent-baseline-20261104-v1.1-archive.zip`。SHA-256 和范围见结果目录 `archive-manifest.json`；包含源码、冻结数据、原始事件、SQLite 检查点和评分，排除密钥、虚拟环境、模型权重和 Qdrant 索引。已校验压缩包和本机凭据扫描。

复现入口、参数和评分说明见 `eval/agent-scenarios/README.md`。回看历史结果直接读归档，不应将重新评分冒充重新运行。下一版先保留代码快照，再使用同一场景和评分口径复测比较。
