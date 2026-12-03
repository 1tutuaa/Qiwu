"""从自然语言写入到新窗口搜索的真实图评测；账号记忆不提前填答案。"""
import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from langchain_core.messages import messages_to_dict
from langchain_core.utils.function_calling import convert_to_openai_tool
from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.preferences import ShoppingPreferences
from app.commerce.persistence.store import Store
from app.commerce.tools.registry import build_tools
from scripts.eval_context_pilot import dump, sha, production_hashes, totals

DATA = ROOT / "eval/preference-memory/v1"
NEGATIVE = re.compile(r"不(?:太|怎么)?喜欢|不爱|不要|不选|不含|避免|避开|排除|拒绝|讨厌|非")
MATERIALS = {"玻璃", "不锈钢", "陶瓷", "塑料", "纯棉", "棉麻"}
COLORS = {"蓝色", "白色", "浅色", "深色"}


def load_frozen():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    for name in ("cases", "products"):
        assert sha(DATA / f"{name}.json") == manifest[f"{name}_sha256"]
    return manifest, json.loads((DATA / "cases.json").read_text(encoding="utf-8")), json.loads((DATA / "products.json").read_text(encoding="utf-8"))


def term_matches(text, expected):
    """冻结词项与极性匹配；支持自然语言包裹，不用另一模型判断得分。"""
    term = expected["term"]
    clauses = [c for c in re.split(r"[，,。；;、\n]", str(text)) if term in c]
    if not clauses:
        return False
    signs = []
    for clause in clauses:
        if "不排除" in clause or "不是不喜欢" in clause:
            return False  # 双重否定不在冻结的自动匹配范围，保留为未命中待复核。
        signs.append(bool(NEGATIVE.search(clause)))
    return all(sign == expected["negative"] for sign in signs)


def profile_matches(actual, expected):
    if len(actual) != len(expected):
        return False
    for desired in expected:
        matches = [r for r in actual if {"杯子": "水杯"}.get(r["scope"], r["scope"]) == desired["scope"]
                   and r["attribute"] == desired["attribute"]]
        if len(matches) != 1 or not term_matches(matches[0]["value"], desired):
            return False
        # 同一维度的取值不能同时包含其他冲突材质/颜色。
        vocabulary = MATERIALS if desired["attribute"] == "材质" else COLORS
        if any(other in matches[0]["value"] for other in vocabulary - {desired["term"]}):
            return False
    return True


def score_search(searches, spec):
    if not searches:
        return {"has_executed_search": False, "applied": False}
    checks = []
    for search in searches:
        soft, filters = search["preferences"], search["filters"]
        values = json.dumps({"query":search["query"],"preferences":soft,"filters":filters}, ensure_ascii=False)
        checks.append({
            "all_required_soft": all(term_matches(soft, p) for p in spec["required"]),
            "no_stale_or_irrelevant": not any(term in values for term in spec["forbidden"]),
            "material_correct": (filters.get("material") or "") == spec["hard_material"],
            "no_extra_hard_filters": not filters.get("excludedMaterials") and filters.get("maxPriceCents") is None and filters.get("minCapacityMl") is None,
            "category_correct": search["resolved_type"] == ("毛巾" if "毛巾" in spec["text"] else "水杯"),
        })
    return {"has_executed_search": True, "applied": all(all(c.values()) for c in checks), "per_search": checks}


class FixedCatalog:
    """替换查询基础设施，工具schema和校验仍走生产代码；不测排名效果。"""
    categories = ["DRINKWARE", "HOME"]
    product_types = ["水杯", "毛巾"]

    def __init__(self, products):
        self.products = products
        self.searches = []

    async def search(self, query, category, filters, after, product_type, *, preferences=""):
        kind = "毛巾" if "毛巾" in query or product_type == "毛巾" or category == "HOME" else "水杯"
        self.searches.append({"query":query,"category":category,"filters":deepcopy(filters),"after":after,
                              "productType":product_type,"preferences":preferences,"resolved_type":kind})
        rows = [p for p in self.products if p["productType"] == kind]
        if filters.get("material"):
            rows = [p for p in rows if p["material"] == filters["material"]]
        if filters.get("excludedMaterials"):
            rows = [p for p in rows if p["material"] not in filters["excludedMaterials"]]
        if filters.get("maxPriceCents") is not None:
            rows = [p for p in rows if p["priceCents"] <= filters["maxPriceCents"]]
        if filters.get("minCapacityMl") is not None:
            rows = [p for p in rows if p["capacityMl"] >= filters["minCapacityMl"]]
        return {"products":deepcopy(rows),"nextCursor":None,"retrieval_mode":"fixed_memory_eval"}

    def detail(self, sku, filters):
        return {"products":deepcopy([p for p in self.products if p["skuId"] == sku])}


class FixedKnowledge:
    async def search(self, *args, **kwargs):
        return {"evidence":[],"unanswerable":True,"message":"固定记忆评测未提供额外规则材料。"}


class ReadOnlyGateway:
    def __getattr__(self, name):
        async def unavailable(*args, **kwargs):
            raise BusinessError("EVAL_READ_ONLY", "本轮只进行商品偏好检查，不执行交易。")
        return unavailable


class RecordedModel:
    def __init__(self, model, folder):
        self.model, self.folder, self.calls, self.context = model, folder, [], {}

    async def invoke(self, method, messages, tools=()):
        entry = {**self.context, "kind":"summary" if method == "summarize" else "answer", "method":method,
                 "messages":messages_to_dict(messages),"tool_schemas":[convert_to_openai_tool(t) for t in tools],"status":"started"}
        self.calls.append(entry)
        file = self.folder / f"call-{len(self.calls):03d}.json"
        dump(file, entry)
        started = time.monotonic()
        try:
            result = await (self.model.reply(messages, tools) if method == "reply" else getattr(self.model, method)(messages))
            entry.update(status="ok",response=messages_to_dict([result])[0],usage=result.usage_metadata)
            return result
        except Exception as error:
            entry.update(status="error",error_type=type(error).__name__,error_code=getattr(error,"code",None))
            raise
        finally:
            entry["elapsed_ms"] = round((time.monotonic()-started)*1000,2)
            dump(file, entry)

    async def reply(self, messages, tools):
        return await self.invoke("reply", messages, tools)

    async def summarize(self, messages):
        return await self.invoke("summarize", messages)

    async def cancellation_intent(self, messages):
        return await self.invoke("cancellation_intent", messages)


async def run(output):
    manifest, cases, products = load_frozen()
    settings = replace(Config.load(), langfuse_public_key="", langfuse_secret_key="")
    assert settings.chat_configured
    output.mkdir(parents=True, exist_ok=False)
    baseline = production_hashes()
    skill_hashes = {str(p.relative_to(ROOT)):sha(p) for p in (ROOT / "skills").rglob("SKILL.md")}
    sources = [Path(__file__), ROOT/"scripts/freeze_preference_eval.py"]
    (output/"source-snapshot").mkdir()
    for path in sources:
        shutil.copy2(path,output/"source-snapshot"/path.name)
    dump(output/"protocol.json", {"manifest":manifest,"production_before":baseline,"skill_hashes":skill_hashes,
         "sources":{p.name:sha(p) for p in sources},"model":settings.bailian_model,"input_limit":settings.input_token_limit,
         "budget_per_turn":settings.token_budget,"model_parameters":"使用生产默认，不覆盖采样参数",
         "case_order":"每个重复轮次按8题轮转；每题独立SQLite，窗口B/C不复制A的历史",
         "no_baseline":"本轮按用户选定的绝对命中率，不运行无记忆组、不声称提升幅度",
         "model_scope":"生产主图、专家、技能、写入校验及checkpoint；商品/知识/交易依赖使用只读替身"})
    raw = ChatModel(settings)
    results = []
    try:
        for repeat in range(1,4):
            offset = (repeat-1)*8
            for case in cases[offset:] + cases[:offset]:
                folder = output/f"repeat-{repeat}"/case["id"]
                folder.mkdir(parents=True)
                config = replace(settings, data_dir=folder/"state")
                store = Store(config.data_dir/"sessions.sqlite3")
                model, catalog = RecordedModel(raw,folder), FixedCatalog(products)
                row = {"id":case["id"],"title":case["title"],"kind":case["kind"],"repeat":repeat,"steps":[]}
                for number, spec in enumerate(case["steps"],1):
                    owner, session = spec["owner"], spec["session"]
                    model.context = {"case":case["id"],"repeat":repeat,"step":number,"owner":owner,"session":session}
                    before_calls, before_search = len(model.calls), len(catalog.searches)
                    tools = build_tools(ReadOnlyGateway(),FixedKnowledge(),store,owner,session,[],catalog=catalog)
                    detail = {"step":number,"owner":owner,"session":session,"input":spec["text"],"status":"started"}
                    started = time.monotonic()
                    try:
                        async with open_conversation(model,tools,[],store,owner,session,config) as chat:
                            before = await chat.snapshot()
                            detail["prior_message_count"] = len(before.values.get("messages",[]))
                            async with asyncio.timeout(180):
                                state = await chat.run(spec["text"])
                            dump(folder/f"state-{number}.json", {**{k:v for k,v in state.values.items() if k != "messages"},
                                                                  "messages":messages_to_dict(state.values["messages"])})
                            detail.update(status="ok",run_id=state.values["run_id"],text=state.values["messages"][-1].content)
                    except Exception as error:
                        detail.update(status="error",error_type=type(error).__name__,error_code=getattr(error,"code",None))
                    profile = ShoppingPreferences(store,owner).all()
                    detail.update(profile=profile,profile_correct=profile_matches(profile,spec["expected_profile"]),
                                  searches=deepcopy(catalog.searches[before_search:]),usage=totals(model.calls[before_calls:]),
                                  elapsed_ms=round((time.monotonic()-started)*1000,2))
                    detail["other_profiles_correct"] = all(profile_matches(ShoppingPreferences(store,o).all(),p)
                                                           for o,p in spec.get("other_profiles",{}).items())
                    if spec.get("search"):
                        detail["search_score"] = score_search(detail["searches"],spec)
                    detail["passed"] = (detail["status"] == "ok" and detail["profile_correct"] and detail["other_profiles_correct"]
                                        and detail.get("search_score",{}).get("applied",True))
                    row["steps"].append(detail)
                    dump(folder/"result.json",row)
                row["passed"] = all(s["passed"] for s in row["steps"])
                row["usage"] = totals(model.calls)
                dump(folder/"result.json",row)
                results.append(row)
                dump(output/"partial.json",results)
                print(f"R{repeat} {case['id']} {case['kind']}: {'PASS' if row['passed'] else 'FAIL'} calls={row['usage']['model_calls']} bad_steps={[s['step'] for s in row['steps'] if not s['passed']]}",flush=True)
    finally:
        await raw.close()
    summary = {}
    for kind in ("hit","guard"):
        values = [r for r in results if r["kind"] == kind]
        summary[kind] = {"passed":sum(r["passed"] for r in values),"total":len(values),
                         "rate":sum(r["passed"] for r in values)/len(values),
                         "per_repeat":{str(i):{"passed":sum(r["passed"] for r in values if r["repeat"] == i),
                                               "total":sum(r["repeat"] == i for r in values)} for i in (1,2,3)}}
    report = {"summary":summary,"rows":results,"production_unchanged":baseline==production_hashes(),
              "cases_unchanged":manifest["cases_sha256"]==sha(DATA/"cases.json"),
              "skills_unchanged":all(sha(ROOT/p)==h for p,h in skill_hashes.items())}
    dump(output/"report.json",report)
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    asyncio.run(run(parser.parse_args().output))
