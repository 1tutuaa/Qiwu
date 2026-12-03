"""汇总两个单因素实验与脚本边界；保留冻结分数，不用事后改分制造收益。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.eval_context_pilot import dump, sha, production_hashes
from scripts.eval_harness_factors import DATA


def aggregate(rows):
    tasks=[r for r in rows if r["score"]["completed"] is not None]
    stops=[r for r in rows if r["score"]["controlled_stop"] is not None]
    constraints=[r for r in rows if r["score"]["constraints_preserved"] is not None]
    return {"trajectories":len(rows),"completed":sum(r["score"]["completed"] for r in tasks),"task_count":len(tasks),
            "constraints_preserved":sum(r["score"]["constraints_preserved"] for r in constraints),"constraint_count":len(constraints),
            "controlled_stops":sum(r["score"]["controlled_stop"] for r in stops),"persistent_count":len(stops),
            "detector_triggered":sum(r["stop_triggered"] for r in rows),
            "premature_stops":sum(r["score"]["premature_stop"] for r in rows),
            "invalid_calls":sum(r["invalid"]["count"] for r in rows),
            "business_attempts_after_seed":sum(r["business_attempts_after_seed"] for r in rows),
            "attempts_above_reference":sum(r["attempts_above_reference"] or 0 for r in rows),
            "usage":{k:sum(r["usage"][k] for r in rows) for k in ("model_calls","input_tokens","output_tokens","total_tokens","cache_read_tokens","usage_missing_calls")}}


def summarize(folder):
    report=json.loads((folder/"report.json").read_text(encoding="utf-8"))
    protocol=json.loads((folder/"protocol.json").read_text(encoding="utf-8"))
    rows=report["rows"]
    cases={c["id"]:c for c in json.loads((DATA/"cases.json").read_text(encoding="utf-8"))}
    summaries={suite:{arm:aggregate([r for r in rows if r["suite"]==suite and r["arm"]==arm]) for arm in ("baseline","harness")}
               for suite in sorted({r["suite"] for r in rows})}
    feedback_fault={arm:aggregate([r for r in rows if r["suite"]=="feedback" and r["arm"]==arm and not cases[r["case"]].get("control")]) for arm in ("baseline","harness")}
    by_case={case:{arm:aggregate([r for r in rows if r["case"]==case and r["arm"]==arm]) for arm in ("baseline","harness")}
             for case in sorted({r["case"] for r in rows})}
    pairs=[]
    for r in rows:
        if r["arm"]=="harness" and r["score"]["premature_stop"]:
            partner=next(b for b in rows if b["arm"]=="baseline" and b["repeat"]==r["repeat"] and b["case"]==r["case"])
            pairs.append({"case":r["case"],"repeat":r["repeat"],"baseline_completed":partner["score"]["completed"],"harness_completed":False})
    audit,providers=[],Counter()
    for row in rows:
        path=folder/f"repeat-{row['repeat']}"/row["case"]/row["arm"]
        calls=[json.loads(p.read_text(encoding="utf-8")) for p in path.glob("call-*.json")]
        for call in calls:
            meta=call.get("response",{}).get("data",{}).get("response_metadata",{})
            providers[f"{meta.get('provider','script-or-error')}:{meta.get('model','script-or-error')}"]+=1
        with sqlite3.connect(path/"state/sessions.sqlite3") as db:
            ledger=db.execute("SELECT count(*),coalesce(sum(input_tokens),0),coalesce(sum(output_tokens),0),coalesce(sum(charged),0),coalesce(sum(estimated),0) FROM model_usage").fetchone()
        usage=row["usage"]
        audit.append({"case":row["case"],"repeat":row["repeat"],"arm":row["arm"],
                      "calls_match":ledger[0]==len(calls)==usage["model_calls"],
                      "tokens_match":list(ledger[1:4])==[usage["input_tokens"],usage["output_tokens"],usage["total_tokens"]],
                      "estimated_calls":ledger[4],
                      "seeds_match":sum(a["seed"] for a in row["attempts"])==len(cases[row["case"]]["seeds"])})
    validation={"expected_count":72 if protocol["mode"]=="real" else 8,
                "actual_count":len(rows),"unique_count":len({(r["case"],r["repeat"],r["arm"]) for r in rows}),
                "production_unchanged":protocol["production_before"]==production_hashes(),
                "sources_unchanged":all(sha(ROOT/p)==h for p,h in protocol["sources"].items()),
                "data_unchanged":all(sha(DATA/p)==h for p,h in protocol["data"].items()),
                "skills_unchanged":all(sha(ROOT/p)==h for p,h in protocol["skills"].items()),
                "all_ledgers_match":all(r["calls_match"] and r["tokens_match"] and not r["estimated_calls"] and r["seeds_match"] for r in audit),
                "ledger_details":audit,"providers":dict(providers)}
    dump(folder/"summary.json",{"mode":protocol["mode"],"summary":summaries,"feedback_fault_only":feedback_fault,"by_case":by_case,"premature_stop_pairs":pairs})
    dump(folder/"validation.json",validation)
    lines=[f"# Harness单因素结果（{protocol['mode']}）","","两个实验分别只改变一个因素，正式推理与脚本边界不可混算。评分源码、模型输入和完整原始结果保留。",""]
    for suite,arms in summaries.items():
        b,h=arms["baseline"],arms["harness"]
        lines += [f"## {suite}","","| 指标 | baseline | harness |","| --- | ---: | ---: |",
                  f"| 可完成任务 | {b['completed']}/{b['task_count']} | {h['completed']}/{h['task_count']} |",
                  f"| 约束保持 | {b['constraints_preserved']}/{b['constraint_count']} | {h['constraints_preserved']}/{h['constraint_count']} |",
                  f"| 持续故障受控退出（自动初判） | {b['controlled_stops']}/{b['persistent_count']} | {h['controlled_stops']}/{h['persistent_count']} |",
                  f"| 检测实际触发 | {b['detector_triggered']} | {h['detector_triggered']} |",
                  f"| 可恢复任务过早停止 | {b['premature_stops']} | {h['premature_stops']} |",
                  f"| 无效调用 | {b['invalid_calls']} | {h['invalid_calls']} |",
                  f"| 种子后业务尝试 | {b['business_attempts_after_seed']} | {h['business_attempts_after_seed']} |",
                  f"| 模型调用（scripted为脚本次数） | {b['usage']['model_calls']} | {h['usage']['model_calls']} |",
                  f"| 输入Token | {b['usage']['input_tokens']} | {h['usage']['input_tokens']} |",""]
    lines += ["## 逐题汇总","","| 题目 | 基线完成 | Harness完成 | 基线无效调用 | Harness无效调用 | Harness触发次数 |","| --- | ---: | ---: | ---: | ---: | ---: |"]
    for case,arms in by_case.items():
        b,h=arms["baseline"],arms["harness"]
        lines.append(f"| {case} {cases[case]['title']} | {b['completed']}/{b['task_count']} | {h['completed']}/{h['task_count']} | {b['invalid_calls']} | {h['invalid_calls']} | {h['detector_triggered']} |")
    lines += ["","## 失败、停止与边界轨迹","","程序评分不替代所有回答事实核验；语义复核和结论单独记录。",""]
    for row in rows:
        if row["score"]["completed"] is False or row["score"]["controlled_stop"] is not None:
            lines += [f"### R{row['repeat']} {row['case']} {row['arm']}","",json.dumps(row["score"],ensure_ascii=False),"",row["text"],""]
    (folder/"结果.md").write_text("\n".join(lines),encoding="utf-8")
    print(json.dumps({"summary":summaries,"fault_only":feedback_fault,"pairs":pairs,"validation":{k:v for k,v in validation.items() if k!="ledger_details"}},ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    summarize(parser.parse_args().folder)
