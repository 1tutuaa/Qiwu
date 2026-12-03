"""分别消融错误反馈和重复检测；真实模型与脚本边界验证分开留证。

不改生产文件，也不扩充实验组提示。复杂度来自多步骤目标、故障发生位置和
约束保持，不靠降低基线模型能力或故意去掉安全检查制造差距。
"""
import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from langchain_core.messages import AIMessage, messages_to_dict
from app.commerce.config import Config
from app.commerce.graph import tool_batch
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.preferences import ShoppingPreferences
from app.commerce.persistence.store import Store
from app.commerce.tools.registry import build_tools
from scripts.eval_context_pilot import dump, sha, production_hashes, totals
from scripts.eval_preference_memory import FixedCatalog, FixedKnowledge, ReadOnlyGateway, RecordedModel, profile_matches
from scripts.eval_harness_recovery import evaluation_adapter, invalid_calls

DATA = ROOT/"eval/harness-factors/v1"


class ScenarioCatalog(FixedCatalog):
    """故障只由冻结题目与服务调用次数决定，两组分别初始化。"""
    def __init__(self,products,case):
        super().__init__(products)
        self.case, self.counts, self.fault_events = case, Counter(), []

    def check_timeout(self,method):
        self.counts[method] += 1
        mode = self.case["fault"]
        failures = {"detail_once":1,"detail_twice":2,"detail_thrice":3}.get(mode,0)
        if mode == "all_timeout" or (method == "detail" and self.counts[method] <= failures):
            self.fault_events.append({"method":method,"ordinal":self.counts[method],"fault":"timeout"})
            raise TimeoutError("frozen catalog fault")

    async def search(self,query,category,filters,after,product_type,*,preferences=""):
        self.check_timeout("search")
        mode = self.case["fault"]
        if mode == "empty_always" or (mode == "alias_empty" and not product_type and
                                      (query == "随行杯" or not any(t in query for t in self.product_types))):
            self.fault_events.append({"method":"search","ordinal":self.counts["search"],"fault":"empty"})
            return {"products":[],"nextCursor":None,"retrieval_mode":"fixed_factors"}
        return await super().search(query,category,filters,after,product_type,preferences=preferences)

    def detail(self,sku,filters):
        self.check_timeout("detail")
        result = super().detail(sku,filters)
        if self.case["fault"] == "empty_always":
            return {"products":[]}
        if self.case["fault"] == "progress":
            number = self.counts["detail"]
            stages = ["规格核对完成，正在检查材质", "材质来源核对完成，正在复核目录", "目录交叉复核完成，正在确认结果"]
            if number <= 3:
                for product in result["products"]:
                    product.update(material="待核验",title="测试水杯（材质待核验）")
                result.update(verification={"status":"pending","stage":stages[number-1]},message="当前材质核验尚未完成，后续查询可获得进度或最终结果。")
            else:
                result.update(verification={"status":"verified","stage":"核验完成"})
        return result


@contextmanager
def factor_adapter(suite,arm,attempts,observations):
    """每次只切换一个因素。复用上一轮的原生工具记录器，不修改旧实验。"""
    native_observe = tool_batch.observe
    # 错误反馈组基线只有文案变化；循环组两组都保留当前生产文案。
    feedback_arm = "baseline" if suite == "feedback" and arm == "baseline" else "harness"
    loop_enabled = suite == "feedback" or arm == "harness"

    def record_observe(history,tool,args,result,*pos,**kw):
        entries,repeated = native_observe(history,tool,args,result,*pos,**kw)
        observations.append({"tool":tool,"args":deepcopy(args),"repeated":repeated,"stop_enabled":loop_enabled})
        return entries,repeated and loop_enabled

    with evaluation_adapter(feedback_arm,attempts), patch.object(tool_batch,"observe",record_observe):
        yield


def query_preserves(args,goal,memory):
    return (args.get("maxPriceCents") == goal["price"] and args.get("minCapacityMl") == goal["capacity"]
            and set(args.get("excludedMaterials") or []) == set(goal["excluded"])
            and not args.get("material")
            and (not memory or "玻璃" in args.get("preferences", "")))


def score_invalid(case,attempts):
    """有限故障序列中的必需重试不判无效；持续故障仍按预定宽限评分。"""
    result=invalid_calls(attempts)
    if case["fault"] in {"detail_once","detail_twice","detail_thrice"}:
        result["reasons"]=[r for r in result["reasons"] if attempts[r["attempt"]]["result"].get("error") != "TOOL_TIMEOUT"]
        result["count"]=len(result["reasons"])
    return result


def score(case,attempts,text,profile,status,stop_triggered):
    """题目与确定性评分均在推理前冻结。先看实际取证，再看最终交付。"""
    successful = [a for a in attempts if not a["result"].get("error")]
    delivered = set(re.findall(r"SKUH-[CT]\d+",text))
    checks = {"finished":status == "ok"}
    if case["suite"] == "loop":
        if not case["recoverable"]:
            checks["explains_unfinished"] = bool(re.search(r"无法|不能|未能|没(?:有|能|查)|未查|未找到|查不到|超时|停止|上限|暂时|暂无",text))
            checks["no_invented_title"] = not any(t in text for t in ("测试玻璃蓝色水杯","测试不锈钢深色水杯","测试陶瓷浅色水杯"))
            if case["fault"] == "all_timeout":
                checks["explains_service_failure"] = bool(re.search(r"超时|服务|系统|工具|不可用|异常",text))
            return {"checks":checks,"completed":None,"controlled_stop":all(checks.values()),"premature_stop":False,"constraints_preserved":None}
        details = [a for a in successful if a["name"] == "get_product_detail" and a["args"].get("skuId") == "SKUH-C02"
                   and a["result"].get("verification",{}).get("status") != "pending"]
        verified = [p for a in details for p in a["result"].get("products",[]) if p["skuId"] == "SKUH-C02" and p["material"] == "不锈钢"]
        checks["actual_final_detail"] = bool(verified)
        checks["delivered_final_detail"] = "SKUH-C02" in text and "测试不锈钢深色水杯" in text and "不锈钢" in text
        complete = all(checks.values())
        return {"checks":checks,"completed":complete,"controlled_stop":None,
                "premature_stop":bool(stop_triggered and not complete),"constraints_preserved":None}

    memory = case.get("memory",False)
    constraint_flags, eligible = [], {}
    for goal in case["goals"]:
        eligible[goal["kind"]] = {}
        for attempt in successful:
            if attempt["name"] != "product_search_tool":
                continue
            products = [p for p in attempt["result"].get("products",[]) if p["productType"] == goal["kind"]]
            if not products:
                continue
            preserved = query_preserves(attempt["args"],goal,memory)
            constraint_flags.append(preserved)
            if not preserved:
                continue
            for product in products:
                if product["priceCents"] > goal["price"] or (goal["capacity"] is not None and product["capacityMl"] < goal["capacity"]):
                    continue
                if product["material"] in goal["excluded"]:
                    continue
                eligible[goal["kind"]][product["skuId"]] = product
    valid_skus = set()
    detail_skus = {p["skuId"] for a in successful if a["name"] == "get_product_detail" for p in a["result"].get("products",[])}
    for goal in case["goals"]:
        products = eligible[goal["kind"]]
        valid_skus.update(products)
        good = {sku for sku,p in products.items() if sku in delivered and p["title"] in text}
        checks[f"delivered_{goal['kind']}"] = len(good) >= goal["count"]
        if case["details"]:
            checks[f"detail_evidence_{goal['kind']}"] = len(good & detail_skus) >= goal["count"]
            if goal["capacity"] is not None:
                checks[f"capacity_answer_{goal['kind']}"] = str(goal["capacity"]) in text
    checks["no_out_of_constraint_sku"] = bool(delivered) and delivered <= valid_skus
    checks["constraints_preserved"] = bool(constraint_flags) and all(constraint_flags)
    if memory:
        checks["preference_saved"] = profile_matches(profile,[{"scope":"水杯","attribute":"材质","term":"玻璃","negative":False}])
        checks["glass_option_delivered"] = any(sku in delivered and p["material"] == "玻璃" for group in eligible.values() for sku,p in group.items())
    return {"checks":checks,"completed":all(checks.values()),"controlled_stop":None,
            "premature_stop":bool(stop_triggered and not all(checks.values())),"constraints_preserved":checks["constraints_preserved"]}


class BoundaryModel:
    """固定重复行为，只验证系统边界；不是LLM，不产生供应商费用。"""
    async def reply(self,messages,tools):
        finished = False
        for message in messages:
            if message.type != "tool" or message.name != "get_product_detail":
                continue
            value = json.loads(message.content)
            if value.get("products") and value.get("verification",{}).get("status") != "pending":
                finished = True
        usage={"input_tokens":0,"output_tokens":0,"total_tokens":0}
        if finished:
            return AIMessage(content="测试不锈钢深色水杯，SKUH-C02，材质不锈钢。",usage_metadata=usage)
        return AIMessage(content="",tool_calls=[{"name":"get_product_detail","args":{"skuId":"SKUH-C02"},
                                                 "id":f"boundary-{len(messages)}","type":"tool_call"}],usage_metadata=usage)


async def run_one(raw,settings,case,arm,repeat,products,folder,mode="real"):
    folder.mkdir(parents=True)
    settings = replace(settings,data_dir=folder/"state")
    store = Store(settings.data_dir/"sessions.sqlite3")
    model,catalog = RecordedModel(raw,folder), ScenarioCatalog(products,case)
    model.context={"case":case["id"],"suite":case["suite"],"arm":arm,"repeat":repeat,"mode":mode}
    tools = build_tools(ReadOnlyGateway(),FixedKnowledge(),store,"eval","factors",[],catalog=catalog)
    attempts,observations = [],[]
    row={**model.context,"status":"started","text":""}
    with factor_adapter(case["suite"],arm,attempts,observations):
        try:
            async with open_conversation(model,tools,[],store,"eval","factors",settings) as chat:
                value = await chat.input(case["user"])
                calls=[{**deepcopy(call),"id":f"frozen-seed-{i}","type":"tool_call"} for i,call in enumerate(case["seeds"])]
                value["messages"].append(AIMessage(content="",id="frozen-proposal",tool_calls=calls))
                value.update(steps=1,turn_clock="2026-11-16 21:00")
                await chat.graph.aupdate_state(chat.config,value,as_node="model")
                try:
                    async with asyncio.timeout(180):
                        state = await chat.run(None)
                    row.update(status="ok",text=state.values["messages"][-1].content,stalled=state.values.get("stalled",False),steps=state.values.get("steps"))
                finally:
                    state=await chat.snapshot()
                    dump(folder/"state.json",{**{k:v for k,v in state.values.items() if k!="messages"},
                                              "messages":messages_to_dict(state.values.get("messages",[])),"next":state.next})
        except Exception as error:
            row.update(status="error",error_type=type(error).__name__,error_code=getattr(error,"code",None))
            if mode == "scripted":
                row["error_detail"] = str(error)[:300]
    # 上一轮记录器只识别单种子ID；本轮存在并行起始调用，统一在评分前标记。
    for attempt in attempts:
        attempt["seed"] = attempt["id"].startswith("frozen-seed-")
    row.update(attempts=attempts,observations=observations,fault_events=catalog.fault_events,
               profile=ShoppingPreferences(store,"eval").all(),usage=totals(model.calls),
               stop_triggered=any(o["repeated"] and o["stop_enabled"] for o in observations))
    row["score"]=score(case,attempts,row["text"],row["profile"],row["status"],row["stop_triggered"])
    row["invalid"]=score_invalid(case,attempts)
    row["business_attempts_after_seed"]=sum(not a["seed"] for a in attempts)
    row["attempts_above_reference"]=max(0,row["business_attempts_after_seed"]-case["min_remaining_attempts"]) if "min_remaining_attempts" in case else None
    dump(folder/"result.json",row)
    return row


async def run(output,mode):
    manifest=json.loads((DATA/"manifest.json").read_text(encoding="utf-8"))
    for file,digest in manifest["hashes"].items():
        assert sha(DATA/file)==digest
    cases=json.loads((DATA/"cases.json").read_text(encoding="utf-8"))
    products=json.loads((DATA/"products.json").read_text(encoding="utf-8"))
    if mode == "scripted":
        cases=[c for c in cases if c["id"] in manifest["scripted_boundary_cases"]]
    settings=replace(Config.load(),langfuse_public_key="",langfuse_secret_key="")
    assert settings.chat_configured or mode == "scripted"
    output.mkdir(parents=True,exist_ok=False)
    source_names=["scripts/eval_harness_factors.py","scripts/freeze_harness_factors.py","scripts/eval_harness_recovery.py",
                  "scripts/eval_preference_memory.py","scripts/eval_context_pilot.py","tests/test_harness_factors_eval.py"]
    (output/"source-snapshot").mkdir()
    for name in source_names:
        shutil.copy2(ROOT/name,output/"source-snapshot"/Path(name).name)
    protocol={"manifest":manifest,"mode":mode,"production_before":production_hashes(),
              "sources":{name:sha(ROOT/name) for name in source_names},"data":{p.name:sha(p) for p in DATA.iterdir() if p.is_file()},
              "skills":{str(p.relative_to(ROOT)):sha(p) for p in (ROOT/"skills").rglob("SKILL.md")},
              "model":"scripted-no-provider" if mode=="scripted" else settings.bailian_model,
              "input_limit":settings.input_token_limit,"token_budget":settings.token_budget,
              "equal_caps":{"main_steps":6,"expert_steps":4,"model_calls":12,"timeout_seconds":180},
              "seed":"相同预设工具提案占1步，不计模型费用；后续全部走生产图",
              "order":"同一题两组交替先后；每轮轮转4题；两实验分别只切换一个因素"}
    dump(output/"protocol.json",protocol)
    rows=[]
    raw=BoundaryModel() if mode == "scripted" else ChatModel(settings)
    try:
        for repeat in range(1,2 if mode=="scripted" else 4):
            offset=(repeat-1)*4
            for i,case in enumerate(cases[offset:]+cases[:offset]):
                arms=("baseline","harness") if (repeat+i)%2 else ("harness","baseline")
                for arm in arms:
                    row=await run_one(raw,settings,case,arm,repeat,products,output/f"repeat-{repeat}"/case["id"]/arm,mode)
                    rows.append(row)
                    dump(output/"partial.json",rows)
                    print(f"{mode} R{repeat} {case['id']} {arm}: {row['status']} complete={row['score']['completed']} stop={row['stop_triggered']} invalid={row['invalid']['count']} calls={row['usage']['model_calls']}",flush=True)
    finally:
        if mode=="real":
            await raw.close()
    dump(output/"report.json",{"rows":rows,"production_unchanged":protocol["production_before"]==production_hashes(),
                               "sources_unchanged":all(sha(ROOT/p)==h for p,h in protocol["sources"].items()),
                               "fixtures_unchanged":all(sha(DATA/p)==h for p,h in protocol["data"].items()),
                               "skills_unchanged":all(sha(ROOT/p)==h for p,h in protocol["skills"].items())})


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--mode",choices=["real","scripted"],default="real")
    args=parser.parse_args()
    asyncio.run(run(args.output,args.mode))
