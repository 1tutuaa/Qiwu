"""只读原始回放证据，生成配对指标、波动与失败清单；不筛掉不利样本。"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.eval_context_pilot import dump, sha, STRATEGIES, production_hashes
from scripts.eval_context_benchmark import load_frozen, audit_ledger

LABELS = {"none": "不压缩", "fold": "只折叠工具结果", "layered": "两层压缩"}


def reduction(before, after):
    return 1 - after / before if before else None


def summarize_rows(rows):
    probes = [p for row in rows for p in row["probes"]]
    known = [p["first_answer_input_tokens"] for p in probes if p["first_answer_input_tokens"] is not None]
    times = sorted(p["elapsed_ms"] for p in probes)
    return {
        "input_tokens": sum(r["usage"]["input_tokens"] for r in rows),
        "output_tokens": sum(r["usage"]["output_tokens"] for r in rows),
        "total_tokens": sum(r["usage"]["total_tokens"] for r in rows),
        "first_answer_input_tokens": sum(known), "first_answer_available": len(known),
        "summary_input_tokens": sum(p["summary_input_tokens"] for p in probes),
        "followup_input_tokens": sum(p["followup_input_tokens"] for p in probes),
        "model_calls": sum(r["usage"]["model_calls"] for r in rows),
        "summary_calls": sum(r["usage"]["summary_calls"] for r in rows),
        "usage_missing_calls": sum(r["usage"]["usage_missing_calls"] for r in rows),
        "cache_read_tokens": sum(r["usage"]["cache_read_tokens"] for r in rows),
        "cache_detail_calls": sum(r["usage"]["cache_detail_calls"] for r in rows),
        "correct_facts": sum(sum(p["scores"].values()) for p in probes),
        "total_facts": sum(len(p["scores"]) for p in probes),
        "completed_probes": sum(p["status"] == "submitted" for p in probes),
        "all_correct_probes": sum(all(p["scores"].values()) for p in probes),
        "total_probes": len(probes), "status_counts": dict(Counter(p["status"] for p in probes)),
        "evidence_calls": sum(len(p["lookups"]) for p in probes),
        "elapsed_ms": sum(times), "p50_ms": statistics.median(times), "p95_ms": times[math.ceil(len(times)*.95)-1],
    }


def paired_metrics(rows, strategy):
    by_key = {(row["repeat"], row["case"], p["probe"], row["strategy"]): p for row in rows for p in row["probes"]}
    direct, completed = [], []
    for key, base in by_key.items():
        if key[-1] != "none":
            continue
        target = by_key.get((*key[:-1], strategy))
        if target is None:
            raise ValueError("缺少配对结果")
        if base["first_answer_input_tokens"] is not None and target["first_answer_input_tokens"] is not None:
            direct.append((base["first_answer_input_tokens"], target["first_answer_input_tokens"]))
        if base["status"] == target["status"] == "submitted":
            completed.append((base["usage"]["input_tokens"], target["usage"]["input_tokens"]))
    def aggregate(pairs):
        before, after = sum(x[0] for x in pairs), sum(x[1] for x in pairs)
        return {"pairs": len(pairs), "baseline_input": before, "target_input": after, "reduction": reduction(before, after)}
    return {"first_answer": aggregate(direct), "both_submitted_net": aggregate(completed)}


def table(rows):
    stats = {s: summarize_rows([r for r in rows if r["strategy"] == s]) for s in STRATEGIES}
    for s in STRATEGIES:
        stats[s]["net_input_reduction"] = reduction(stats["none"]["input_tokens"], stats[s]["input_tokens"])
        stats[s]["net_total_reduction"] = reduction(stats["none"]["total_tokens"], stats[s]["total_tokens"])
        stats[s]["fact_accuracy"] = stats[s]["correct_facts"] / stats[s]["total_facts"]
        stats[s]["paired"] = paired_metrics(rows, s)
    return stats


def render(root):
    report = json.loads((root / "report.json").read_text(encoding="utf-8"))
    protocol = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
    manifest, cases = load_frozen()
    rows = report["rows"]
    assert len(rows) == report["expected_rows"] == 108
    assert len({(r["repeat"],r["case"],r["strategy"]) for r in rows}) == 108
    assert report["production_unchanged"] and report["cases_unchanged"]
    assert protocol["production_before"] == production_hashes()
    assert protocol["manifest"]["cases_sha256"] == manifest["cases_sha256"]
    model_names, failed, diagnostics, call_count, ledger_differences = set(), [], [], 0, []
    for row in rows:
        folder = root / f"repeat-{row['repeat']}" / row["case"] / row["strategy"]
        calls = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("call-*.json"))]
        call_count += len(calls)
        assert len(calls) == row["usage"]["model_calls"]
        assert audit_ledger(folder, row) == row["ledger"]
        if not row["ledger"]["matches_usage"]:
            ledger_differences.append({"case": row["case"], "repeat": row["repeat"], "strategy": row["strategy"],
                                       "ledger": row["ledger"], "provider_usage": row["usage"]})
        assert sum((c.get("usage") or {}).get("input_tokens",0) for c in calls) == row["usage"]["input_tokens"]
        assert sum((c.get("usage") or {}).get("output_tokens",0) for c in calls) == row["usage"]["output_tokens"]
        for c in calls:
            if c.get("provider_response"):
                model_names.add(c["provider_response"]["model"])
        for probe in row["probes"]:
            if not all(probe["scores"].values()):
                item = {"case":row["case"],"repeat":row["repeat"],"strategy":row["strategy"],
                        "probe":probe["probe"],"status":probe["status"],"scores":probe["scores"],"actual":probe["actual"],
                        "error_type":probe.get("error_type"),"error_code":probe.get("error_code")}
                item["expected"] = next(p["expected"] for c in cases if c["id"] == row["case"] for p in c["probes"] if p["id"] == probe["probe"])
                item["diagnosis"] = "fact_mismatch" if probe["status"] == "submitted" else probe["status"]
                if any(c["probe"] == probe["probe"] and c["kind"] == "summary" and
                       c.get("provider_response",{}).get("finish_reason") == "length" for c in calls):
                    item["diagnosis"] = "summary_output_truncated"
                # 只做失败归因，不把并发回查+提交违规的正确字段补进主指标。
                matching = [c for c in calls if c["probe"] == probe["probe"] and c["kind"] == "answer"]
                last = matching[-1].get("response",{}).get("data",{}) if matching else {}
                item["last_tool_calls"] = last.get("tool_calls",[])
                item["last_text"] = last.get("content","")
                failed.append(item)
            if probe["lookups"]:
                diagnostics.append({"case":row["case"],"repeat":row["repeat"],"strategy":row["strategy"],"probe":probe["probe"],
                                    "lookups":len(probe["lookups"]),"followup_input":probe["followup_input_tokens"]})
    overall = table(rows)
    per_repeat = {str(i): table([r for r in rows if r["repeat"] == i]) for i in (1,2,3)}
    per_case = {case["id"]: table([r for r in rows if r["case"] == case["id"]]) for case in cases}
    per_profile = {p: table([r for r in rows if r["profile"] == p]) for p in sorted({r["profile"] for r in rows})}
    per_cohort = {p: table([r for r in rows if r["cohort"] == p]) for p in sorted({r["cohort"] for r in rows})}
    summary = {"overall":overall,"per_repeat":per_repeat,"per_case":per_case,"per_profile":per_profile,"per_cohort":per_cohort,
               "failures":failed,"lookup_diagnostics":diagnostics,"audit":{"model_calls":call_count,"models":sorted(model_names),
               "all_ledgers_match":all(r["ledger"]["matches_usage"] for r in rows),"ledger_differences":ledger_differences,
               "provider_usage_sums_match":True,"production_unchanged":True,"cases_unchanged":True}}
    dump(root / "summary.json", summary)
    lines = ["# 上下文压缩正式回放评测", "", "12组固定对话 × 3检查点 × 3次重复 × 3种策略。每策略108次检查、540次字段判断。",
             "", "6组来自已知小试回归，6组为运行前新增并冻结的题目；新增商品数据使用既有冻结目录。所有组都是构造回放，不是线上用户抽样。", "",
             "## 直接压缩与实际净收益", "", "直接指标只看每检查点首次回答请求；净指标计入摘要和回查后的所有模型调用。均为供应商实际usage，不用UTF-8字节估算替代。", "",
             "|策略|首次回答输入Token|直接有效配对|直接减少|全部输入Token|净输入减少|含输出总Token|严格事实/提交通过|",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for s,m in overall.items():
        rate=m["paired"]["first_answer"]["reduction"]
        lines.append(f"|{LABELS[s]}|{m['first_answer_input_tokens']:,}|{m['paired']['first_answer']['pairs']}/108|{rate:.2%}|{m['input_tokens']:,}|{m['net_input_reduction']:.2%}|{m['total_tokens']:,}|{m['correct_facts']}/{m['total_facts']}（{m['fact_accuracy']:.2%}）|")
    lines += ["", "严格评分沿用冻结规则：字段和值类型都正确，且按要求单独提交检查答案。格式或工具提交协议失败也计错，不在看到结果后放宽规则。", "",
              "## 成本拆分", "", "|策略|首次回答输入|摘要输入|回查等后续输入|摘要调用|证据工具调用|模型调用|", "|---|---:|---:|---:|---:|---:|---:|"]
    for s,m in overall.items():
        lines.append(f"|{LABELS[s]}|{m['first_answer_input_tokens']:,}|{m['summary_input_tokens']:,}|{m['followup_input_tokens']:,}|{m['summary_calls']}|{m['evidence_calls']}|{m['model_calls']}|")
    lines += ["", "## 三次重复的波动", "", "|重复|策略|直接输入减少|净输入减少|总Token减少|严格正确字段|完成检查点|", "|---|---|---:|---:|---:|---:|---:|"]
    for repeat, values in per_repeat.items():
        for s,m in values.items():
            lines.append(f"|{repeat}|{LABELS[s]}|{m['paired']['first_answer']['reduction']:.2%}|{m['net_input_reduction']:.2%}|{m['net_total_reduction']:.2%}|{m['correct_facts']}/{m['total_facts']}|{m['completed_probes']}/{m['total_probes']}|")
    lines += ["", "总体降幅用全部配对Token合计计算，不取最好一次，也不简单平均每题百分比。重复测同一组事实不能当作增加了独立样本。", "",
              "## 按场景查看（三次合计）", "", "|场景|不压缩输入|只折叠输入|两层输入|两层净输入减少|两层严格字段通过|", "|---|---:|---:|---:|---:|---:|"]
    for case in cases:
        values=per_case[case['id']]; m=values['layered']
        lines.append(f"|{case['id']} {case['title']}|{values['none']['input_tokens']:,}|{values['fold']['input_tokens']:,}|{m['input_tokens']:,}|{m['net_input_reduction']:.2%}|{m['correct_facts']}/{m['total_facts']}|")
    lines += ["", "## 各类输入的直接效果", "", "|预先定义的类别|只折叠直接减少|两层直接减少|只折叠净输入减少|两层净输入减少|", "|---|---:|---:|---:|---:|"]
    for profile, values in per_profile.items():
        a,b=values['fold'],values['layered']
        lines.append(f"|{profile}|{a['paired']['first_answer']['reduction']:.2%}|{b['paired']['first_answer']['reduction']:.2%}|{a['net_input_reduction']:.2%}|{b['net_input_reduction']:.2%}|")
    lines += ["", "这些类别在运行前确定：long_tools为4组长工具结果，long_discussion为6组长讨论，mixed为1组混合输入，short_control为1组短对话。不能把长工具组的降幅写成所有对话平均降幅。", "",
              "## 已知回归题与新增题", "", "|来源|策略|直接输入减少|净输入减少|严格字段通过|", "|---|---|---:|---:|---:|"]
    for cohort, values in per_cohort.items():
        for s,m in values.items():
            lines.append(f"|{cohort}|{LABELS[s]}|{m['paired']['first_answer']['reduction']:.2%}|{m['net_input_reduction']:.2%}|{m['correct_facts']}/{m['total_facts']}|")
    lines += ["", "新增题在本轮调用前冻结，未用于调整生产策略；题目仍由工程侧构造，并非外部独立盲测。", "",
              "## 完成情况与失败", "", "|策略|提交完成|全部字段通过的检查点|两侧均完成配对数|完成配对的净输入减少|", "|---|---:|---:|---:|---:|"]
    for s,m in overall.items():
        pair=m['paired']['both_submitted_net']
        lines.append(f"|{LABELS[s]}|{m['completed_probes']}/{m['total_probes']}|{m['all_correct_probes']}/{m['total_probes']}|{pair['pairs']}|{pair['reduction']:.2%}|")
    for item in failed:
        lines += ["",f"- R{item['repeat']} {item['case']} {item['strategy']} {item['probe']}：{item['diagnosis']}；失败字段：{', '.join(k for k,v in item['scores'].items() if not v)}。"]
    if not failed:
        lines.append("\n全部检查通过。")
    lines += ["", "完整失败返回及最后一次工具调用保存在 summary.json.failures，主指标保留原始评分。若失败导致提前结束，需要结合两侧都完成的配对结果看成本，不能将提前终止当作优化。", "",
              "## 时延、缓存与核对", "", "|策略|累计耗时秒|每检查点P50毫秒|P95毫秒|缓存读取Token|usage缺失调用|", "|---|---:|---:|---:|---:|---:|"]
    for s,m in overall.items():
        lines.append(f"|{LABELS[s]}|{m['elapsed_ms']/1000:.2f}|{m['p50_ms']:.1f}|{m['p95_ms']:.1f}|{m['cache_read_tokens']:,}|{m['usage_missing_calls']}|")
    lines += ["", f"模型实际返回：{', '.join(sorted(model_names))}。共{call_count}次请求，账本全部精确匹配：{summary['audit']['all_ledgers_match']}。生产代码、冻结题目指纹不变。",
              "", "首次回答缺失不按0算直接压缩率，百分比只在有效配对上计算；上表直接Token列列出已发生量，配对基线分母详见summary.json。净成本仍包含失败检查点的已发生用量。",
              "", f"供应商原始usage与聚合结果逐份核对一致；有{len(ledger_differences)}份账本存在保守预占差异，详见summary.json.audit.ledger_differences。摘要输出截断时适配层会抛异常，生产账本可能没有拿到usage而保留预占；评测观测层已在解析前捕获响应，因此此类成本按实际usage计入，没有丢弃。",
              "", "耗时含摘要及回查，顺序随案例和重复轮换，但缓存冷热未严格控制，不换算货币费用，不外推生产延迟。", "",
              "## 使用边界", "", "- 固定历史回放，只开放证据工具及只读答案提交工具，没有执行完整业务图、真实交易或专家图。",
              "- 初始历史为预制输入，不计生成成本；统计三个后续检查点的增量调用成本。",
              "- 长讨论含比较模板，冗余较多；新增题使用冻结目录字段提高内容差异，但仍非真实用户轨迹。",
              "- 只有12组对话；每组15个字段判断存在重复与关联。三次重复用于观察波动，不意味着324道独立问题。",
              "- 只检查指定事实及提交协议，不证明所有摘要陈述准确，也不是购物任务成功率。",
              "- 未修改生产压缩策略；未覆盖连续多次摘要累积损失、超大单轮和服务故障。",
              "- 简历应注明离线回放、输入/总Token口径、对比基线，不能声称线上成本或任务成功率改善。", "",
              "原始结果：report.json；汇总与失败归因：summary.json；输入输出：repeat-*/C*/策略/call-*.json；运行前协议：protocol.json；固定题目：../../../context-compression/benchmark-v1/对话与答案.md。", ""]
    (root / "结果.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(overall, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--run",type=Path,required=True)
    render(parser.parse_args().run)
