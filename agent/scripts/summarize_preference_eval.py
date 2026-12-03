"""根据冻结评分重新核对命中结果，并审计新窗口历史、数据库和实际查询。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.eval_preference_memory import load_frozen, profile_matches, score_search
from scripts.eval_context_pilot import dump, sha, production_hashes, totals


def summarize(folder):
    report=json.loads((folder/"report.json").read_text(encoding="utf-8"))
    protocol=json.loads((folder/"protocol.json").read_text(encoding="utf-8"))
    manifest,cases,_=load_frozen()
    by_id={c["id"]:c for c in cases}
    rows=report["rows"]
    assert len(rows)==72 and len({(r["repeat"],r["id"]) for r in rows})==72
    assert production_hashes()==protocol["production_before"]
    assert all(report[k] for k in ("production_unchanged","cases_unchanged","skills_unchanged"))
    failures,errors,audits,all_calls=[],[],[],[]
    fresh_hits=0
    for row in rows:
        root=folder/f"repeat-{row['repeat']}"/row["id"]
        calls=[json.loads(p.read_text(encoding="utf-8")) for p in sorted(root.glob("call-*.json"))]
        assert totals(calls)==row["usage"]
        all_calls.extend(calls)
        case=by_id[row["id"]]
        for result,spec in zip(row["steps"],case["steps"],strict=True):
            assert result["profile_correct"]==profile_matches(result["profile"],spec["expected_profile"])
            if spec.get("search"):
                assert result["search_score"]==score_search(result["searches"],spec)
            if not result["passed"]:
                reasons=[]
                if result["status"]!="ok":
                    reasons.append("runtime_error")
                if not result["profile_correct"] or not result["other_profiles_correct"]:
                    reasons.append("profile_mismatch")
                checks=result.get("search_score",{})
                if checks and not checks["has_executed_search"]:
                    reasons.append("no_executed_search")
                for check in checks.get("per_search",[]):
                    for key,okay in check.items():
                        if not okay and key not in reasons:
                            reasons.append(key)
                failures.append({"repeat":row["repeat"],"case":row["id"],"step":result["step"],
                                 "status":result["status"],"expected":spec,"actual_profile":result["profile"],
                                 "actual_searches":result["searches"],"search_score":result.get("search_score"),
                                 "error_type":result.get("error_type"),"reasons":reasons,"text":result.get("text")})
        final=row["steps"][-1]
        if row["kind"]=="hit":
            assert final["prior_message_count"]==0, "命中题探测窗口不应有旧历史"
            first=next(c for c in calls if c["step"]==final["step"] and c["method"]=="reply")
            humans=[m["data"]["content"] for m in first["messages"] if m["type"]=="human"]
            assert humans==[final["input"]], "新窗口复制了来源消息"
            fresh_hits+=1
        with sqlite3.connect(root/"state/sessions.sqlite3") as db:
            model_count,inputs,outputs,estimated=db.execute(
                "SELECT COUNT(*),COALESCE(SUM(input_tokens),0),COALESCE(SUM(output_tokens),0),COALESCE(SUM(estimated),0) FROM model_usage").fetchone()
            tool_errors=db.execute("SELECT name,details FROM run_events WHERE kind='tool' AND status='error'").fetchall()
            records=db.execute("SELECT owner,scope,attribute,value FROM shopping_preferences ORDER BY owner,scope,attribute").fetchall()
        audit={"repeat":row["repeat"],"case":row["id"],"model_calls":model_count,"estimated_calls":estimated,
               "ledger_matches":(model_count,inputs,outputs,estimated)==(row["usage"]["model_calls"],row["usage"]["input_tokens"],row["usage"]["output_tokens"],0)}
        for owner in {s["owner"] for s in row["steps"]}:
            latest=next(s for s in reversed(row["steps"]) if s["owner"]==owner)
            actual=[{"scope":r[1],"attribute":r[2],"value":r[3]} for r in records if r[0]==owner]
            assert sorted(actual,key=lambda p:(p['scope'],p['attribute']))==sorted(latest["profile"],key=lambda p:(p['scope'],p['attribute']))
        audits.append(audit)
        errors.extend({"repeat":row["repeat"],"case":row["id"],"tool":name,**json.loads(details)} for name,details in tool_errors)
    per_case={case["id"]:{"title":case["title"],"kind":case["kind"],
                          "passed":sum(r["passed"] for r in rows if r["id"]==case["id"]),"total":3} for case in cases}
    evidence={"summary":report["summary"],"per_case":per_case,"failures":failures,"tool_errors":errors,
              "tool_error_counts":dict(Counter(e.get("code","unknown") for e in errors)),"usage":totals(all_calls),
              "audit":{"fresh_hit_windows":fresh_hits,"expected_fresh_windows":48,"production_unchanged":True,
                       "frozen_inputs_unchanged":True,"skills_unchanged":True,"all_ledgers_match":all(a["ledger_matches"] for a in audits),
                       "ledgers":audits}}
    dump(folder/"summary.json",evidence)
    hit,guard=report["summary"]["hit"],report["summary"]["guard"]
    lines=["# 长期偏好记忆命中率评测结果", "", "16组应复用偏好的固定场景、8组防误用场景，每组3次独立重复。每条轨迹从空账号清单开始，由真实模型自行决定写入，再通过生产图在新窗口搜索。", "",
           "|指标|通过/总数|比例|", "|---|---:|---:|",
           f"|跨会话偏好命中率|{hit['passed']}/{hit['total']}|{hit['rate']:.2%}|",
           f"|防误用场景通过率（单独分母）|{guard['passed']}/{guard['total']}|{guard['rate']:.2%}|", "",
           "命中须同时满足：整个轨迹各步持久化清单正确；新窗口真正执行搜索；所有执行查询使用正确软偏好、不携带失效值或额外硬筛选。不是靠回复中出现偏好词计分。", "",
           "## 三次重复", "", "|重复|记忆命中|防误用|", "|---|---:|---:|"]
    for rep in ("1","2","3"):
        h,g=hit["per_repeat"][rep],guard["per_repeat"][rep]
        lines.append(f"|{rep}|{h['passed']}/{h['total']}|{g['passed']}/{g['total']}|")
    lines += ["", "## 逐场景", "", "|编号|场景|类型|通过次数|", "|---|---|---|---:|"]
    for identifier,value in per_case.items():
        lines.append(f"|{identifier}|{value['title']}|{value['kind']}|{value['passed']}/3|")
    lines += ["", "## 失败与修正", ""]
    if not failures:
        lines.append("本轮没有最终轨迹失败。仍保留所有中间模型提案、工具拒绝与修正，不把最终成功说成第一次提案必然正确。")
    for fail in failures:
        lines.append(f"- R{fail['repeat']} {fail['case']} 第{fail['step']}步：{', '.join(fail['reasons'])}，详见summary.json.failures。")
    lines += ["", "其中no_executed_search表示没有执行查询，可能是合理补问，仅代表该检查未完成，并非已经误用偏好；no_stale_or_irrelevant表示已执行查询实际携带了失效或不适用的偏好。两种情况不混为一谈。"]
    lines += ["", "生产工具返回错误次数："+json.dumps(evidence["tool_error_counts"],ensure_ascii=False)+"。完整明细见summary.json.tool_errors。", "",
              "## 用量和核对", "", f"- 真实模型调用{len(all_calls)}次；输入Token {evidence['usage']['input_tokens']:,}，输出Token {evidence['usage']['output_tokens']:,}；usage缺失调用{evidence['usage']['usage_missing_calls']}次。",
              f"- 48个命中题探测窗口均确认此前没有聊天消息；首次模型输入只含本窗口当前买家原话，没有复制来源窗口的对话。",
              f"- 数据库最终清单逐份核对；72份调用账本全部与原始usage匹配：{evidence['audit']['all_ledgers_match']}。",
              "- 生产Python、冻结数据及Skill指纹保持不变。只有评测文件和文档变更。", "",
              "## 能说明什么", "", "本轮证明的是明确中文习惯在当前实现中能否完成提取、校验、持久化、跨窗口注入和搜索参数使用。没有提前给数据库填入正确答案。",
              "", "商品返回采用固定只读替身，模型、主图、专家、Skill、原话校验、偏好表和checkpoint使用生产实现；不评商品排名或真实业务服务。没有无记忆对照组，所以只报告命中率，不写提升了多少。",
              "", "16组命中题的3次重复不是48种独立用户表达；题目以常见材质、颜色和明确习惯为主，未覆盖任意口语、隐含偏好、多语言和线上复杂分布。即使本批全对，也不能宣称线上100%或任意偏好都能理解。", "",
              "## 复查入口", "", "- 固定原话及答案：../../../preference-memory/v1/题目与评分规则.md；协议：../../../preference-memory/v1/评测协议.md。",
              "- 原始报告：report.json；核对汇总：summary.json；协议及生产指纹：protocol.json。",
              "- 逐组：repeat-*/M*或G*/result.json；真实模型输入/响应：call-*.json；实际图状态：state-*.json；持久化：state/sessions.sqlite3与checkpoints.sqlite3。", ""]
    (folder/"结果.md").write_text("\n".join(lines),encoding="utf-8")
    print(json.dumps({"summary":evidence["summary"],"usage":evidence["usage"],"tool_error_counts":evidence["tool_error_counts"],
                      "audit":{k:v for k,v in evidence["audit"].items() if k!="ledgers"}},ensure_ascii=False))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--run",type=Path,required=True)
    summarize(parser.parse_args().run)
