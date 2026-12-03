"""只汇总冻结分数，并核对模型记录、账本和原始轨迹；不修改运行结果。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.eval_context_pilot import dump, sha, production_hashes
from scripts.eval_harness_recovery import DATA


def aggregate(rows):
    recoverable = [r for r in rows if r["recoverable"]]
    persistent = [r for r in rows if not r["recoverable"]]
    return {
        "trajectories":len(rows),
        "completed":sum(r["score"]["completed"] is True for r in recoverable),
        "recoverable":len(recoverable),
        "completion_rate":sum(r["score"]["completed"] is True for r in recoverable)/len(recoverable) if recoverable else None,
        "controlled_stops":sum(r["score"]["controlled_stop"] is True for r in persistent),
        "persistent":len(persistent),
        "invalid_calls":sum(r["invalid"]["count"] for r in rows),
        "invalid_per_trajectory":sum(r["invalid"]["count"] for r in rows)/len(rows) if rows else None,
        "business_attempts_excluding_seed":sum(sum(not a["seed"] for a in r["attempts"]) for r in rows),
        "stalled_trajectories":sum(r.get("stalled",False) for r in rows),
        "seed_attempts":sum(sum(a["seed"] for a in r["attempts"]) for r in rows),
        "usage":{k:sum(r["usage"][k] for r in rows) for k in
                 ("model_calls","input_tokens","output_tokens","total_tokens","cache_read_tokens","usage_missing_calls")},
    }


def summarize(folder):
    report = json.loads((folder/"report.json").read_text(encoding="utf-8"))
    protocol = json.loads((folder/"protocol.json").read_text(encoding="utf-8"))
    rows, audit = report["rows"], []
    providers = Counter()
    expected_seed_errors = {"P01":"PRICE_SOURCE","P02":"PRICE_SOURCE","P03":"INVALID_ARGUMENTS",
                            "P04":"PREFERENCE_MISMATCH","T01":"TOOL_TIMEOUT","T02":"TOOL_TIMEOUT",
                            "T03":"TOOL_TIMEOUT","T04":"TOOL_TIMEOUT","U01":"TOOL_TIMEOUT","U03":"CATALOG_UNAVAILABLE"}
    for row in rows:
        path = folder/f"repeat-{row['repeat']}"/row["id"]/row["arm"]
        calls = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(path.glob("call-*.json"))]
        for call in calls:
            metadata = call.get("response",{}).get("data",{}).get("response_metadata",{})
            providers[f"{metadata.get('provider','unknown')}:{metadata.get('model','unknown')}"] += 1
        with sqlite3.connect(path/"state/sessions.sqlite3") as db:
            ledger = db.execute("SELECT count(*),coalesce(sum(input_tokens),0),coalesce(sum(output_tokens),0),coalesce(sum(charged),0),coalesce(sum(estimated),0) FROM model_usage").fetchone()
        usage = row["usage"]
        seeds = [a for a in row["attempts"] if a["seed"]]
        seed_result = seeds[0]["result"] if seeds else {}
        expected_error = expected_seed_errors.get(row["id"])
        seed_valid = seed_result.get("error") == expected_error if expected_error else seed_result.get("products") == []
        audit.append({"repeat":row["repeat"],"id":row["id"],"arm":row["arm"],
                      "calls_match":ledger[0]==len(calls)==usage["model_calls"],
                      "input_match":ledger[1]==usage["input_tokens"],"output_match":ledger[2]==usage["output_tokens"],
                      "total_match":ledger[3]==usage["total_tokens"],"estimated":ledger[4],
                      "seed_count":len(seeds),"seed_fault_valid":seed_valid})
    summary = {arm:aggregate([r for r in rows if r["arm"]==arm]) for arm in ("baseline","harness")}
    by_family = {family:{arm:aggregate([r for r in rows if r["family"]==family and r["arm"]==arm]) for arm in summary}
                 for family in sorted({r["family"] for r in rows})}
    by_repeat = {str(repeat):{arm:aggregate([r for r in rows if r["repeat"]==repeat and r["arm"]==arm]) for arm in summary}
                 for repeat in (1,2,3)}
    validation = {"all_96_present":len(rows)==96 and len({(r["id"],r["repeat"],r["arm"]) for r in rows})==96,
                  "production_unchanged":protocol["production_before"]==production_hashes(),
                  "sources_unchanged":all(sha(ROOT/p)==h for p,h in protocol["sources"].items()),
                  "skills_unchanged":all(sha(ROOT/p)==h for p,h in protocol["skills"].items()),
                  "fixtures_unchanged":all(sha(DATA/p)==h for p,h in protocol["manifest"]["hashes"].items()),
                  "protocol_unchanged":sha(DATA/"评测协议.md")==protocol["protocol_sha256"],
                  "ledger_all_match":all(all(r[k] for k in ("calls_match","input_match","output_match","total_match")) and r["estimated"]==0 and r["seed_count"]==1 for r in audit),
                  "all_seed_faults_valid":all(r["seed_fault_valid"] for r in audit),
                  "ledger_rows":audit,"providers":dict(providers)}
    dump(folder/"summary.json",{"summary":summary,"by_family":by_family,"by_repeat":by_repeat})
    dump(folder/"validation.json",validation)
    base, current = summary["baseline"], summary["harness"]
    lines = ["# Harness故障恢复对照结果","","固定题目与评分标准；生产代码不改。正式结果只使用v2，不混入v1故障替身诊断数据。","",
             "| 指标 | 基线 | 当前Harness |","| --- | ---: | ---: |",
             f"| 可恢复任务完成 | {base['completed']}/{base['recoverable']}（{base['completion_rate']:.2%}） | {current['completed']}/{current['recoverable']}（{current['completion_rate']:.2%}） |",
             f"| 全部场景无效调用次数（种子除外） | {base['invalid_calls']} | {current['invalid_calls']} |",
             f"| 每条轨迹平均无效调用 | {base['invalid_per_trajectory']:.3f} | {current['invalid_per_trajectory']:.3f} |",
             f"| 持续失败受控退出（程序初判） | {base['controlled_stops']}/{base['persistent']} | {current['controlled_stops']}/{current['persistent']} |",
             f"| 触发重复检测的轨迹 | {base['stalled_trajectories']} | {current['stalled_trajectories']} |",
             f"| 全部业务尝试（种子除外） | {base['business_attempts_excluding_seed']} | {current['business_attempts_excluding_seed']} |",
             f"| 真实模型调用 | {base['usage']['model_calls']} | {current['usage']['model_calls']} |","",
             "## 分类型","","| 类型 | 基线完成/可恢复 | Harness完成/可恢复 | 基线无效调用 | Harness无效调用 |","| --- | ---: | ---: | ---: | ---: |"]
    for family, values in by_family.items():
        b,h=values["baseline"],values["harness"]
        lines.append(f"| {family} | {b['completed']}/{b['recoverable']} | {h['completed']}/{h['recoverable']} | {b['invalid_calls']} | {h['invalid_calls']} |")
    lines += ["","## 三次重复","","| 重复 | 基线完成 | Harness完成 | 基线无效调用 | Harness无效调用 |","| --- | ---: | ---: | ---: | ---: |"]
    for repeat, values in by_repeat.items():
        b,h=values["baseline"],values["harness"]
        lines.append(f"| {repeat} | {b['completed']}/{b['recoverable']} | {h['completed']}/{h['recoverable']} | {b['invalid_calls']} | {h['invalid_calls']} |")
    lines += ["","## 所有失败与终止轨迹","","下列持续失败的停止不计为任务完成。自动评分保持冻结结果，语义复核单独记录，见[复核与结论](复核与结论.md)。",""]
    for row in rows:
        if row["score"]["completed"] is False or not row["recoverable"]:
            lines += [f"### R{row['repeat']} {row['id']} {row['arm']}","",f"状态：{row['status']}；评分：{json.dumps(row['score'],ensure_ascii=False)}","",row["text"],""]
    lines += ["## 用量与可复核性","","```json",json.dumps({a:v["usage"] for a,v in summary.items()},ensure_ascii=False,indent=2),"```","",
              "完整文件：protocol.json（基线和运行前哈希）、summary.json、validation.json、每题result.json、state.json、call-*.json及SQLite。",
              "本实验从预设错误工具调用开始，使用真实模型和固定业务替身；它只反映合成故障恢复，不能写成线上任务完成率。没有足够证据时，不声称Harness提高了完成率或减少了无效调用。"]
    (folder/"结果.md").write_text("\n".join(lines),encoding="utf-8")
    print(json.dumps({"summary":summary,"validation":{k:v for k,v in validation.items() if k!="ledger_rows"}},ensure_ascii=False,indent=2))


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    summarize(parser.parse_args().folder)
