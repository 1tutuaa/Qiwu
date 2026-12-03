"""复核已保存的执行证据，不重新运行Agent，不覆盖初版报告。"""
import argparse
import ast
import asyncio
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from app.commerce.catalog.documents import load_documents
from app.commerce.config import Config
from app.commerce.models.chat import ChatModel
from app.commerce.governance.tracing import configured_client, flush_traces
from .judge import judge, POLICY
from .scoring import metrics
from .runner import save_report, digest


class SnapshotStore:
    def __init__(self, cards, owner):
        self.cards={c["id"]:c for c in cards}
        self.owner=owner

    def session_cards(self,session,owner):
        return self.cards if owner==self.owner else {}

    def get(self,identifier,owner):
        if owner!=self.owner:
            raise ValueError("快照归属错误")
        return self.cards[identifier]


def probe_names():
    tree=ast.parse(Path("scripts/agent_eval/scenarios.py").read_text(encoding="utf-8-sig"))
    names=set()
    for node in ast.walk(tree):
        if isinstance(node,ast.Subscript) and isinstance(node.value,ast.Attribute) and node.value.attr=="probes":
            if isinstance(node.slice,ast.Constant) and isinstance(node.slice.value,str):
                names.add(node.slice.value)
    return names


def restore_context(source,row,cases,config,catalog,destination):
    folder=source/f'{row["case_id"]}-r{row["repetition"]}'
    data=json.loads((folder/"events.json").read_text(encoding="utf-8"))
    events=data["events"]; snapshots=data["snapshots"]
    bindings={}
    for e in events:
        if e["kind"]=="card_saved":
            if e["phase"]=="fixture" and e["output"]["kind"]=="order":
                bindings["action_id"]=e["output"]["id"]
            if e["output"]["kind"]=="cancel":
                bindings["cancel_action_id"]=e["output"]["id"]
        if e["kind"]=="decision_result" and e["phase"]=="fixture":
            identifier=e["output"].get("result",{}).get("orderId")
            if identifier:
                bindings["order_id"]=str(identifier)
        if e["kind"]=="selection_binding":
            bindings["selected_sku"]=e["sku"]
        if row["case_id"]=="A08" and e["phase"]=="task" and e["kind"]=="tool" and e.get("output",{}).get("nextCursor") and "cursor" not in bindings:
            bindings["cursor"]=e["output"]["nextCursor"]
    old=row.get("metrics") or {}
    probes={c["name"]:c["passed"] for c in old.get("outcome_checks",[]) if c["name"] in probe_names()}
    trajectory_probes={c["name"]:c["passed"] for c in old.get("trajectory_checks",[]) if c["name"] in {
        "both_independent_branches_entered","independent_tasks_dispatched_in_first_batch"}}
    result=next((e["output"] for e in reversed(events) if e["kind"]=="chat_result" and e["phase"]=="task"),{})
    dest=destination/folder.name
    dest.mkdir()
    return SimpleNamespace(case=cases[row["case_id"]],root=dest,recorder=SimpleNamespace(events=events),
        session=data["session_id"],owner="1001",config=config,
        store=SnapshotStore(snapshots[-1]["cards"] if snapshots else [],"1001"),
        snapshots=snapshots,bindings=bindings,probes=probes,trajectory_probes=trajectory_probes,
        catalog=catalog,created_orders={s for snapshot in snapshots for s in snapshot["orders"]},
        last_result=result)


async def run(args):
    source=Path(args.source);output=Path(args.output)
    output.mkdir(parents=True,exist_ok=False)
    original=json.loads((source/"report.json").read_text(encoding="utf-8"))
    if args.cases:
        wanted=set(args.cases.split(","))
        original["results"]=[r for r in original["results"] if r["case_id"] in wanted]
        original["planned_runs"]=len(original["results"])
        original["planned_cases"]=len({r["case_id"] for r in original["results"]})
    cases={c["id"]:c for c in json.loads(Path("eval/agent-scenarios/v1/cases.json").read_text(encoding="utf-8"))}
    docs=load_documents(Path("eval/agent-scenarios/v1/products.json"))
    catalog=SimpleNamespace(documents=docs,by_sku={d.product_id:d for d in docs})
    config=replace(Config.load(),langfuse_release="evaluator-reviewed-v1")
    model=ChatModel(config)
    report={k:copy.deepcopy(v) for k,v in original.items() if k not in {"results","aggregate"}}
    report.update({"source_report":str(source/"report.json"),"agent_execution_reused":True,
                   "review_version":"reviewed-v1",
                   "reviewer_sha256":digest(__file__),
                   "review_judge_policy_sha256":hashlib.sha256(POLICY.encode()).hexdigest(),
                   "terminal_goals_sha256":digest("eval/agent-scenarios/terminal_goals.json"),
                   "review_adjustments":[
                       "明确原场景的预期终点，缺地址正确补问、正确拒绝错误请求视为相应任务成功。",
                       "A09按原允许路径处理近邻结果；不额外要求检索不得返回任何近邻。",
                       "裁判输入包含Agent实际收到的固定系统规则，事实引用必须指向有效工具、状态或系统规则。",
                       "裁判输出按严格schema校验，格式或引用不合法时仅允许一次修正，保存每次原文。",
                       "未重新运行Agent，软偏好被填写成硬上限等真实参数错误继续保留。"],
                   "results":[]})
    lock=asyncio.Lock();semaphore=asyncio.Semaphore(3)
    async def review(row):
        async with semaphore:
            ctx=restore_context(source,row,cases,config,catalog,output)
            result=copy.deepcopy(row)
            result["prior_result"]=str(source/ctx.root.name/"result.json")
            result.pop("judge_error",None)
            try:
                judged=await judge(ctx,model)
                result["metrics"]=metrics(ctx,judged)
                if result["status"]=="failed":
                    result["metrics"]["task_success"]=0
                result["review_status"]="scored"
            except Exception as error:
                result["metrics"]=metrics(ctx,None)
                result["review_status"]="unscorable"
                result["judge_error"]={"type":type(error).__name__,"message":str(error)[:200]}
            client=configured_client(config)
            if client:
                m=result["metrics"]
                values={"task_success":m["task_success"],"trajectory_match":m["trajectory_match"],
                        "tool_call_f1":(m["tool_call_f1"] or {}).get("f1"),"faithfulness":m["faithfulness"]}
                for trace in result.get("trace_ids",[]):
                    for name,value in values.items():
                        if value is not None:
                            client.create_score(trace_id=trace,name=name+".reviewed",value=float(value),
                                data_type="NUMERIC",comment=f'{row["case_id"]} r{row["repetition"]} reviewed-v1',
                                metadata={"evaluator":"reviewed-v1","case_id":row["case_id"],"repetition":row["repetition"]})
            (ctx.root/"result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
            async with lock:
                report["results"].append(result)
                report["results"].sort(key=lambda r:(r["case_id"],r["repetition"]))
                save_report(output,report)
                print(f'{row["case_id"]} r{row["repetition"]} {result["review_status"]} task={result["metrics"]["task_success"]} trajectory={result["metrics"]["trajectory_match"]}',flush=True)
    try:
        await asyncio.gather(*(review(row) for row in original["results"]))
    finally:
        await model.close();await flush_traces(config)
    print(json.dumps(report["aggregate"],ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",required=True)
    parser.add_argument("--output",required=True)
    parser.add_argument("--cases")
    asyncio.run(run(parser.parse_args()))


if __name__=="__main__":
    main()
