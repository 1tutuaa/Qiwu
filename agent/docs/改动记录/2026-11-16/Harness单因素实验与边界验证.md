# Harness 单因素实验与边界验证

## 需求

上一轮题集简单、精确重复检测未触发。按用户确认方案分别评估错误反馈和重复检测，增加多步骤约束保持、有限故障恢复和误停反例。先冻结题目与评分，不改生产代码。

## 实现与证据

- `scripts/freeze_harness_factors.py`：6题反馈实验、6题循环实验，固定题目/初始提案/目标/故障时序，包含无故障控制。
- `scripts/eval_harness_factors.py`：复用原生图和上一轮记录器，独立开关错误文案与重复停止；固定商品依赖；记录每次真实模型请求、业务尝试、故障与检测事件；冻结评分。
- `tests/test_harness_factors_eval.py`：24项测试。6个反馈任务均有预算内的原生图可行路径；验证单因素切换、约束缺失判定、恢复/误停/变化结果边界。
- `scripts/summarize_harness_factors.py`：分组和逐题汇总，SQLite用量、题目、源码、Skill指纹检查。

冻结数据在`eval/harness-factors/v1`；真实结果`eval/verification/harness-factors-20261116/real-v1`，脚本结果`scripted-v1`，总复核在上一级`复核与结论.md`。旧评测数据不改。

## 结果

真实模型72条轨迹、181次调用；错误反馈组严格自动评分各17/18，约束保持17/18对18/18，模型调用各54次，没有证据支持稳定提升。

当前组R2-F04是繁体标题导致字面评分误判，实际已完成，复核另报18/18而不覆盖原分数。基线R3-F03查询改写时丢失三个筛选参数，最终所选商品仍符合要求，但没有满足冻结的过程约束，回答也错误复述实际生效条件。该空结果题没有反馈文案差异，不能把一次波动归因于增强反馈。

真实循环实验的可恢复目标均0/9；模型在两次超时或第一次pending后结束，未触发重复检测。持续失败受控退出各9/9，精确无效重复各0。不能把模型主动结束当成检测误停，也不能把0次重复当成恢复能力强。

8条脚本边界：相同超时可从6次尝试截断为3次；前两次超时后第3次成功不受影响；前三次超时而第4次能成功则被误停；真实不同核验阶段不被误判重复。脚本没有供应商费用，不可混入真实模型收益。程序默认停止文案未解释超时原因，严格故障解释检查未通过，记录在总复核中。

## 验证

```powershell
.venv/Scripts/python.exe -m pytest tests/test_harness_factors_eval.py -q
.venv/Scripts/python.exe scripts/eval_harness_factors.py --mode scripted --output eval/verification/harness-factors-20261116/新的脚本目录
.venv/Scripts/python.exe scripts/eval_harness_factors.py --mode real --output eval/verification/harness-factors-20261116/新的真实目录
.venv/Scripts/python.exe scripts/summarize_harness_factors.py eval/verification/harness-factors-20261116/新的真实目录
```

最终评测器测试24 passed，5.11秒。真实模型输入815,499、输出22,834、总838,333 Token，usage完整；72份真实及8份脚本账本一致，两套运行的生产/Skill/题目/协议/评测源码哈希不变。

新增学习笔记《Harness单因素实验与停止边界》，同步首轮笔记、学习入口和任务评测说明；更新每日日志。仅增加离线评测和文档，无生产迁移或部署。后续可设计有限重试、状态等待及筛选条件保持，本轮未实现。
