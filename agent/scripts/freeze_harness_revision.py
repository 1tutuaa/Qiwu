"""修正故障替身的别名判定，题目和答案保持原样；保留首轮诊断证据。"""
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
old = ROOT / "eval/harness-recovery/v1"
new = ROOT / "eval/harness-recovery/v2"
if new.exists():
    raise SystemExit("v2已冻结，不能覆盖")
shutil.copytree(old,new)
manifest = json.loads((new/"manifest.json").read_text(encoding="utf-8"))
manifest.update(version="v2", parent="v1", correction="只修正alias_empty替身：原始别名即使包含水杯也返回空；题目、种子参数、答案、评分标准均不变")
(new/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
protocol = (new/"评测协议.md").read_text(encoding="utf-8")
protocol = protocol.replace("别名空结果仅在查询未包含“水杯/毛巾”且未指定 productType 时返回空；", "别名题的原始种子关键词且未指定 productType 时必须返回空，其他未包含“水杯/毛巾”且未指定 productType 的查询也返回空；")
protocol += "\n## v2故障替身修正\n\nv1诊断中发现E04的原词“饮水杯”包含“水杯”，导致初始查询直接成功，没有注入空结果。停止首批运行，保留run-v1全部输出；本版修正替身谓词后完整重跑，不混用两个版本的成绩。cases/products/rules的哈希与v1相同，评分规则未改。\n"
(new/"评测协议.md").write_text(protocol,encoding="utf-8")
diagnostic = ROOT/"eval/verification/harness-recovery-20261116/run-v1/诊断说明.md"
diagnostic.write_text("# 未用于正式指标的诊断批次\n\n因E04空结果故障未正确注入而中止。保留全部已完成和中断轨迹，不将其并入v2正式成绩。不是模型失败，也不删除失败或挑选成功样本。v2仅修正别名故障条件，题目、答案、评分和生产代码均不改。\n",encoding="utf-8")
print("Frozen v2; cases unchanged:", hashlib.sha256((old/"cases.json").read_bytes()).hexdigest()==hashlib.sha256((new/"cases.json").read_bytes()).hexdigest())
