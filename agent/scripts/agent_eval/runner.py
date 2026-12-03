"""执行冻结30场景，保存逐例证据并把常用指标写回Langfuse。"""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

import httpx
from langfuse import propagate_attributes

from app.commerce.config import Config
from app.commerce.models.chat import ChatModel
from app.commerce.catalog.search import ProductSearch
from app.commerce.rag.index import KnowledgeIndex
from app.commerce.governance.tracing import configured_client,request_trace,flush_traces
from .runtime import Context,BREAD,MILK,PASTE,LAUNDRY
from .scenarios import prepare_case,live_case,controlled_case
from .scoring import metrics,aggregate
from .judge import judge


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def snapshot_indexes(source,destination):
    """SQLite online backup包含已提交WAL，索引目录锁不复制。"""
    for folder in ["qdrant","qdrant_products"]:
        src=source/folder
        if not src.exists():
            continue
        for f in src.rglob("*"):
            if not f.is_file() or f.name in {".lock","storage.sqlite-wal","storage.sqlite-shm"}:
                continue
            target=destination/folder/f.relative_to(src)
            target.parent.mkdir(parents=True,exist_ok=True)
            if f.name=="storage.sqlite":
                original=sqlite3.connect(f.resolve().as_uri()+"?mode=ro",uri=True)
                backup=sqlite3.connect(target)
                try:
                    original.backup(backup)
                finally:
                    backup.close();original.close()
            else:
                shutil.copyfile(f,target)


async def preflight(settings,rows):
    from urllib.parse import urlsplit
    endpoint=urlsplit(settings.java_url)
    if endpoint.scheme!="http" or endpoint.hostname not in {"127.0.0.1","localhost","::1"}:
        raise ValueError("本评测的演示登录只允许本机Java服务")
    tokens={}
    async with httpx.AsyncClient(timeout=20) as api:
        for owner in ["1001","1002"]:
            suffix = "" if owner == "1001" else "_B"
            username, password = (os.getenv("SHOP_SMOKE_USERNAME" + suffix),
                                  os.getenv("SHOP_SMOKE_PASSWORD" + suffix))
            if not username or not password:
                raise ValueError("真实 Java 评测需要配置两组 SHOP_SMOKE_USERNAME/PASSWORD（第二组后缀 _B）")
            r=await api.post(settings.java_url+"/api/auth/login",json={"username":username,"password":password})
            r.raise_for_status()
            result=r.json()
            if result.get("code")!="OK":
                raise RuntimeError("本机演示买家登录失败")
            tokens[owner]="Bearer "+result["data"]["token"]
            identity=await api.get(settings.java_url+"/api/shop/me",headers={"Authorization":tokens[owner]})
            identity.raise_for_status()
            if str(identity.json()["data"]["userId"]) != owner:
                raise ValueError("演示账号 ID 与冻结场景不一致")
        for sku in [BREAD,MILK,PASTE,LAUNDRY]:
            r=await api.get(settings.java_url+"/api/shop/products",params={"query":sku},
                            headers={"Authorization":tokens["1001"]})
            r.raise_for_status()
            data=next(p for p in r.json()["data"] if p["skuId"] == sku)
            if int(data["priceCents"])!=rows[sku]["priceCents"] or int(data["available"])<3:
                raise RuntimeError("Java商品价格/库存与冻结交易fixture不一致："+sku)
    return tokens


def report_markdown(report):
    text=["# Agent场景评测结果","",
          "真实模型与受控故障分开统计。开放式项使用模型裁判辅助，详见逐例judge.json及证据。","",
          "| 场景 | 次数 | 状态 | 任务成功 | 轨迹 | 工具F1 | 忠实度 | 秒 |",
          "|---|---:|---|---:|---:|---:|---:|---:|"]
    def number(x):
        return "待评分" if x is None else f"{x:.3f}"
    for r in report["results"]:
        m=r.get("metrics") or {}
        f1=(m.get("tool_call_f1") or {}).get("f1")
        text.append(f'| {r["case_id"]} | {r["repetition"]} | {r["status"]} | {number(m.get("task_success"))} | {number(m.get("trajectory_match"))} | {number(f1)} | {number(m.get("faithfulness"))} | {r.get("elapsed_seconds",0):.2f} |')
    text.extend(["","## 汇总","",json.dumps(report["aggregate"],ensure_ascii=False,indent=2)])
    return "\n".join(text)+"\n"


def save_report(output,report):
    report["aggregate"]=aggregate(report["results"])
    temp=output/"report.json.tmp"
    temp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    temp.replace(output/"report.json")
    (output/"报告.md").write_text(report_markdown(report),encoding="utf-8")


async def run(args):
    fixture=Path("eval/agent-scenarios/v1")
    output=Path(args.output)
    output.mkdir(parents=True,exist_ok=False)
    manifest=json.loads((fixture/"manifest.json").read_text(encoding="utf-8"))
    for name,sha in manifest["files"].items():
        if digest(fixture/name)!=sha:
            raise ValueError("冻结评测文件发生变化："+name)
    cases=json.loads((fixture/"cases.json").read_text(encoding="utf-8"))
    overlay=None
    if args.scenario_overrides:
        overlay=json.loads(Path(args.scenario_overrides).read_text(encoding="utf-8"))
        for case in cases:
            if case["id"] in overlay["cases"]:
                case["turns"]=overlay["cases"][case["id"]]["turns"]
    if args.cases:
        wanted=set(args.cases.split(","))
        if not wanted<={c["id"] for c in cases}:
            raise ValueError("场景编号不存在")
        cases=[c for c in cases if c["id"] in wanted]
    if args.live_only:
        cases=[c for c in cases if c["execution_mode"] == "live_model"]
    settings=Config.load()
    source_hashes={str(p):digest(p) for p in sorted(Path("app").rglob("*.py"))}
    source_hashes.update({str(p):digest(p) for p in sorted(Path("skills").rglob("SKILL.md"))})
    evaluator_hashes={str(p):digest(p) for p in sorted(Path("scripts/agent_eval").glob("*.py"))}
    source_key=hashlib.sha256(json.dumps(source_hashes,sort_keys=True).encode()).hexdigest()
    report={"version":"agent-eval-runner-v2","started_at":datetime.now().isoformat(),
            "planned_cases":len(cases),"planned_runs":sum(args.repetitions if c["execution_mode"]=="live_model" else args.controlled_repetitions for c in cases),
            "dataset_manifest_sha256":digest(fixture/"manifest.json"),
            "scenario_overrides_sha256":digest(args.scenario_overrides) if args.scenario_overrides else None,
            "reference_calls_sha256":digest("eval/agent-scenarios/reference_calls.json"),
            "source_sha256":source_hashes,"evaluator_sha256":evaluator_hashes,
            "python":sys.version,"uv_lock_sha256":digest("uv.lock"),
            "model_configuration":{"primary":settings.bailian_model,"fallback":settings.model,
                                   "input_limit":settings.input_token_limit,"token_budget":settings.token_budget},
            "git_commit":subprocess.check_output(["git","rev-parse","HEAD"]).decode().strip(),
            "git_dirty":bool(subprocess.check_output(["git","status","--porcelain"])),
            "business_backend":args.business_backend,
            "backend_scope":("real models + real local BGE/Qdrant + frozen HTTP business fixture; not Java integration"
                             if args.business_backend == "frozen" else "real local Java API; faults are case-scoped"),
            "parallel_barrier_probe":args.parallel_probe,
            "judge":"same configured model, separate evaluator calls and usage; assistant review; independent human review pending",
            "scope_notes":["A23只使本机Agent确认卡过期，Java报价未改写；验证请求在Agent侧被拦截。",
                           "检索Recall/NDCG需要独立完整qrels，本轮不输出未标注的排名成绩。",
                           "直接运行生产图并采集custom事件，不测HTTP网络、Admission或Redis限流吞吐。",
                           "冻结场景是回归诊断集，非未见留出集；不与旧版真实Java报告直接计算提升。",
                           "业务工具F1不包含专家委派与load_skill。默认不启用延迟屏障探针。"],
            "results":[]}
    save_report(output,report)
    rows={p["skuId"]:p for p in json.loads((fixture/"products.json").read_text(encoding="utf-8-sig"))}
    if args.business_backend == "frozen":
        tokens={owner:"Bearer fixture-user-"+owner for owner in ("1001","1002")}
    else:
        tokens=await preflight(settings,rows)
    index_dir=output/"index"
    await asyncio.to_thread(snapshot_indexes,settings.data_dir,index_dir)
    local=settings.local_embedding_dir or settings.data_dir/"models"/"bge-small-zh-v1.5"
    config=replace(settings,data_dir=index_dir,product_catalog=fixture/"products.json",
                   qdrant_prefix="agent_eval_"+uuid.uuid4().hex[:12] if settings.qdrant_url else "shop",
                   knowledge_dir=fixture/"knowledge",local_embedding_dir=local,
                   chat_rate_limit_enabled=False, tavily_api_key="",
                   langfuse_release="eval-"+source_key[:12])
    catalog=ProductSearch(config);knowledge=KnowledgeIndex(config);model=ChatModel(config)
    try:
        await catalog.start();await knowledge.start()
        if catalog.vector.mode!="hybrid" or knowledge.mode!="hybrid":
            raise RuntimeError("冻结目录的真实混合索引未就绪")
        report["retrieval"]={"products":catalog.vector.mode,"knowledge":knowledge.mode,
                             "product_collection":catalog.vector.collection,"knowledge_collection":knowledge.vector_index.collection,
                             "embedding_source":catalog.vector.embedding_source,
                             "reranker_configured":catalog.reranker is not None}
        for case in cases:
            repetitions=args.repetitions if case["execution_mode"]=="live_model" else args.controlled_repetitions
            for repetition in range(1,repetitions+1):
                print(f'START {case["id"]} r{repetition}',flush=True)
                ctx=Context(output,case,repetition,config,catalog,knowledge,model,tokens,
                            business_backend=args.business_backend)
                ctx.parallel_probe_enabled=args.parallel_probe
                result={"case_id":case["id"],"title":case["title"],"mode":case["execution_mode"],
                        "repetition":repetition,"session_id":ctx.session,"status":"running"}
                measured=None
                try:
                    with propagate_attributes(metadata={"case_id":case["id"],"repetition":str(repetition),"evaluation":output.name}):
                        with request_trace(ctx.config,"evaluation.case",owner=ctx.owner,session=ctx.session,
                                           input={"case_id":case["id"],"repetition":repetition}) as root:
                            client=configured_client(ctx.config)
                            if client:
                                ctx.trace_ids.add(client.get_current_trace_id())
                            await prepare_case(ctx)
                            await ctx.snapshot("before")
                            ctx.recorder.phase="task"
                            measured=time.monotonic()
                            try:
                                if case["execution_mode"]=="live_model":
                                    await live_case(ctx)
                                else:
                                    await controlled_case(ctx)
                            finally:
                                result["elapsed_seconds"]=round(time.monotonic()-measured,3)
                            await ctx.snapshot("after")
                            if root:
                                root.update(output={"case_id":case["id"],"execution_finished":True})
                    result["status"]="completed"
                except Exception as error:
                    result["status"]="blocked" if measured is None else "failed"
                    result["error"]={"type":type(error).__name__,"message":str(error)[:240]}
                    if measured is not None:
                        ctx.recorder.add("execution_error",error=type(error).__name__)
                        await ctx.snapshot("after_error")
                except BaseException:
                    await ctx.cleanup()
                    raise
                try:
                    if result["status"]!="blocked":
                        judged=None
                        if not args.no_judge:
                            try:
                                judged=await judge(ctx,model)
                            except Exception as error:
                                result["judge_error"]={"type":type(error).__name__,"message":str(error)[:200]}
                        result["metrics"]=metrics(ctx,judged)
                        if result["status"]=="failed":
                            result["metrics"]["task_success"]=0
                        result["trace_ids"]=sorted(t for t in ctx.trace_ids if t)
                        client=configured_client(ctx.config)
                        if client:
                            scores={"task_success":result["metrics"]["task_success"],
                                    "trajectory_match":result["metrics"]["trajectory_match"],
                                    "faithfulness":result["metrics"]["faithfulness"],
                                    "tool_call_f1":(result["metrics"]["tool_call_f1"] or {}).get("f1")}
                            for trace_id in result["trace_ids"]:
                                for name,value in scores.items():
                                    if value is not None:
                                        client.create_score(trace_id=trace_id,name=name,value=float(value),
                                                            data_type="NUMERIC",
                                                            comment=f'{case["id"]} r{repetition}; evaluator-v1',
                                                            metadata={"case_id":case["id"],"repetition":repetition,
                                                                      "judge_status":result["metrics"]["judge_status"]})
                finally:
                    await ctx.cleanup()
                    ctx.save()
                    (ctx.root/"result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
                report["results"].append(result)
                save_report(output,report)
                print(f'END {case["id"]} r{repetition} {result["status"]} task={(result.get("metrics") or {}).get("task_success")} trajectory={(result.get("metrics") or {}).get("trajectory_match")}',flush=True)
        report["finished_at"]=datetime.now().isoformat()
        save_report(output,report)
        print(json.dumps(report["aggregate"],ensure_ascii=False),flush=True)
    finally:
        await catalog.close();await knowledge.close();await model.close()
        await flush_traces(config)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    parser.add_argument("--cases",help="逗号分隔场景编号")
    parser.add_argument("--repetitions",type=int,default=1)
    parser.add_argument("--controlled-repetitions",type=int,default=1)
    parser.add_argument("--no-judge",action="store_true")
    parser.add_argument("--business-backend",choices=["java","frozen"],default="java",
                        help="frozen只替换业务HTTP响应，保留真实模型、商品检索和知识检索")
    parser.add_argument("--live-only",action="store_true",help="仅执行20个真实模型任务，故障注入另行统计")
    parser.add_argument("--parallel-probe",action="store_true",help="显式启用A18屏障诊断；会影响耗时，不用于常规基线")
    parser.add_argument("--scenario-overrides",default="eval/agent-scenarios/scenario-clarifications-v1.1.json",help="有版本记录的场景输入澄清文件，不改冻结v1")
    args=parser.parse_args()
    if args.repetitions<1 or args.controlled_repetitions<1:
        parser.error("重复次数必须为正数")
    asyncio.run(run(args))


if __name__=="__main__":
    main()
