"""合并保留初版、校准评分和明确商品卡指代的补测，输出版本化基线。"""
import argparse
import copy
import csv
import json
from pathlib import Path
import shutil
import uuid

from types import SimpleNamespace
from app.commerce.catalog.documents import load_documents
from app.commerce.config import Config
from app.commerce.governance.tracing import configured_client,mask_credentials
from .review import restore_context
from .runner import save_report,digest
from .scoring import metrics


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--baseline",required=True)
    parser.add_argument("--review",required=True)
    parser.add_argument("--decisions",required=True)
    parser.add_argument("--selection",required=True)
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    base=Path(args.baseline);review=Path(args.review);decisions=Path(args.decisions);selection=Path(args.selection)
    out=Path(args.output);out.mkdir(parents=True,exist_ok=False)
    original=json.loads((base/"report.json").read_text(encoding="utf-8"))
    reviewed=json.loads((review/"report.json").read_text(encoding="utf-8"))
    repaired=json.loads((decisions/"report.json").read_text(encoding="utf-8"))
    clarified=json.loads((selection/"report.json").read_text(encoding="utf-8"))
    rows={(r["case_id"],r["repetition"]):(r,base,review) for r in reviewed["results"]}
    for r in repaired["results"]:
        rows[r["case_id"],r["repetition"]]=(r,base,decisions)
    for r in clarified["results"]:
        rows[r["case_id"],r["repetition"]]=(r,selection,selection)
    assert len(rows)==70
    cases={c["id"]:c for c in json.loads(Path("eval/agent-scenarios/v1/cases.json").read_text(encoding="utf-8"))}
    docs=load_documents(Path("eval/agent-scenarios/v1/products.json"))
    catalog=SimpleNamespace(documents=docs,by_sku={d.product_id:d for d in docs})
    config=Config.load();client=configured_client(config)
    trace_prefix=None
    report={k:copy.deepcopy(v) for k,v in original.items() if k not in {"results","aggregate"}}
    report.update({
        "version":"agent-baseline-v1.1","results":[],
        "execution_reports":{"initial":str(base/"report.json"),"review":str(review/"report.json"),
                             "decision_review":str(decisions/"report.json"),"selection_supplement":str(selection/"report.json")},
        "scenario_overlay_sha256":digest("eval/agent-scenarios/scenario-clarifications-v1.1.json"),
        "terminal_goals_sha256":digest("eval/agent-scenarios/terminal_goals.json"),
        "final_evaluator_sha256":{str(p):digest(p) for p in Path("scripts/agent_eval").glob("*.py")},
        "actual_agent_executions":73,
        "primary_metric_runs":70,
        "notes":[
            "主表使用20条真实模型场景各3次和10条受控场景各1次。原始70次均保留，A16的3次歧义输入作为诊断记录，主表采用明确指向第二张商品卡的3次补测。",
            "初版与校准评分均保留。校准按原场景处理正确补问/拒绝、近邻检索以及裁判证据引用，没有调整Agent提示词或行为。",
            "任务与轨迹用确定性业务断言加模型裁判辅助，回答忠实度为模型裁判估计；仍需人工抽查。并非公开基准或未见样本泛化结论。",
            "源码、冻结数据和评测器文件指纹用于定位当前开发版；v0.2.0标签没有移动。",
            "A23校验Agent侧卡片过期拦截，Java报价未改写；检索排名qrels未补全，未报告Recall/NDCG。",
        ]})
    for key in sorted(rows):
        old,execution_root,judgment_root=rows[key]
        result=copy.deepcopy(old)
        ctx=restore_context(execution_root,result,cases,config,catalog,out)
        folder=f'{result["case_id"]}-r{result["repetition"]}'
        raw_judge=json.loads((judgment_root/folder/"judge.json").read_text(encoding="utf-8"))
        result["metrics"]=metrics(ctx,raw_judge["result"])
        result["review_status"]="scored"
        result.pop("judge_error",None)
        result["evidence_file"]=str(execution_root/folder/"events.json")
        result["judge_file"]=str(judgment_root/folder/"judge.json")
        result["judge_policy_sha256"]=raw_judge["policy_sha256"]
        result["scenario_clarified"]=key[0]=="A16"
        result["trace_urls"]=[]
        for trace in result.get("trace_ids",[]):
            if client:
                if trace_prefix is None:
                    trace_prefix=client.get_trace_url(trace_id=trace).rsplit("/",1)[0]
                result["trace_urls"].append(trace_prefix+"/"+trace)
                m=result["metrics"]
                values={"task_success":m["task_success"],"trajectory_match":m["trajectory_match"],
                        "tool_call_f1":(m["tool_call_f1"] or {}).get("f1"),"faithfulness":m["faithfulness"]}
                for name,value in values.items():
                    if value is not None:
                        client.create_score(trace_id=trace,name=name+".baseline_v1_1",value=float(value),
                            score_id=str(uuid.uuid5(uuid.NAMESPACE_URL,f"{out.name}:{key}:{name}")),
                            data_type="NUMERIC",comment=f'{key[0]} r{key[1]} baseline-v1.1',
                            metadata={"evaluator":"baseline-v1.1","case_id":key[0],"repetition":key[1]})
        (ctx.root/"result.json").write_text(json.dumps(mask_credentials(data=result),ensure_ascii=False,indent=2),encoding="utf-8")
        shutil.copyfile(judgment_root/folder/"judge.json",ctx.root/"judge.json")
        report["results"].append(result)
    save_report(out,report)
    (out/"initial-report.json").write_text(json.dumps(original,ensure_ascii=False,indent=2),encoding="utf-8")
    shutil.copyfile("eval/agent-scenarios/reference_calls.json",out/"reference_calls.json")
    shutil.copyfile("eval/agent-scenarios/terminal_goals.json",out/"terminal_goals.json")
    shutil.copyfile("eval/agent-scenarios/scenario-clarifications-v1.1.json",out/"scenario-clarifications-v1.1.json")
    with (out/"metrics.csv").open("w",encoding="utf-8-sig",newline="") as f:
        fields=["case_id","repetition","mode","task_success","trajectory_match","tool_call_f1","faithfulness","elapsed_seconds","input_tokens","output_tokens","trace_url"]
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for r in report["results"]:
            m=r["metrics"]
            writer.writerow({"case_id":r["case_id"],"repetition":r["repetition"],"mode":r["mode"],
                "task_success":m["task_success"],"trajectory_match":m["trajectory_match"],
                "tool_call_f1":(m["tool_call_f1"] or {}).get("f1"),"faithfulness":m["faithfulness"],
                "elapsed_seconds":r["elapsed_seconds"],"input_tokens":m["input_tokens"],"output_tokens":m["output_tokens"],
                "trace_url":(r["trace_urls"] or [""])[0]})
    if client:
        client.flush()
    print(json.dumps(report["aggregate"],ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
