# Harness 故障恢复对照评测

## 需求和范围

按用户确认的基线先冻结题目与评分，再对比任务完成率和无效调用次数，生产代码不改，同步学习笔记。

基线保留当前模型、提示词、工具、安全校验及预算上限；仅去掉错误反馈中的操作修正建议、关闭同参同结果停止检测。实验组使用当前生产实现。两项组合消融，不单独归因。

## 新增内容

- `scripts/freeze_harness_eval.py`：冻结12题可恢复任务、4题持续失败/压力题、商品与规则。
- `scripts/freeze_harness_revision.py`：修正v1“饮水杯”含“水杯”导致故障未注入的问题，冻结v2说明；题目及答案哈希不变。
- `scripts/eval_harness_recovery.py`：真实模型、生产LangGraph、原生校验和SQLite；进程内故障服务与基线开关；固定种子恢复、逐调用留证与冻结评分。
- `scripts/summarize_harness_recovery.py`：分组汇总、逐题报告、账本与源码指纹复核。
- `tests/test_harness_recovery_eval.py`：7项测试，覆盖无效调用计数、基线补丁恢复、原生参数校验、循环停止/统一上限及全部别名种子注入。

## 结果

每题每组3次，共96条正式轨迹；可恢复任务每组36条，持续失败每组12条。

| 指标 | baseline | 当前Harness |
| --- | ---: | ---: |
| 故障后任务完成 | 36/36，100% | 36/36，100% |
| 无效调用（起始种子不计） | 0 | 0 |
| 持续失败受控退出 | 12/12 | 12/12 |
| 同参同结果检测触发 | 0 | 0 |
| 业务尝试（起始种子不计） | 62 | 68 |
| 真实模型调用 | 104 | 109 |
| 累计输入Token | 452,230 | 474,588 |

没有测得完成率或无效调用优势。当前任务中模型能自行修复，遇到持续失败会改写参数，未触发精确重复检测。不能据此包装成线上收益或简历中的提升百分比。过程复述的个别不准确说明保留在复核文档中，不把受控退出解释为完整事实正确率。

## 验证与复现

```powershell
.venv/Scripts/python.exe -m pytest tests/test_harness_recovery_eval.py -q
.venv/Scripts/python.exe scripts/eval_harness_recovery.py --output eval/verification/harness-recovery-20261116/新的独立目录
.venv/Scripts/python.exe scripts/summarize_harness_recovery.py eval/verification/harness-recovery-20261116/新的独立目录
```

实际测试7 passed。正式运行213次真实模型调用，usage完整；96份账本一致。代码、Skill、固定输入、运行器/评分函数和协议哈希不变，96个种子均触发预期故障。运行目录拒绝覆盖，重跑会产生真实模型费用。

- [冻结协议](../../../eval/harness-recovery/v2/评测协议.md)
- [正式结果](../../../eval/verification/harness-recovery-20261116/run-v2/结果.md)
- [复核与结论](../../../eval/verification/harness-recovery-20261116/run-v2/复核与结论.md)
- [原始诊断说明](../../../eval/verification/harness-recovery-20261116/run-v1/诊断说明.md)

学习笔记新增《Harness故障恢复怎样做对比评测》，更新学习入口及总体任务评测笔记。生产文件未修改，无部署或数据库迁移；删除本次离线评测输出只会移除评测证据，不影响运行服务。
