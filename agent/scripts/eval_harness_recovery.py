"""离线故障恢复对照：使用真实模型和生产图，只在进程内替换故障服务及消融开关。

先冻结题目、错误反馈映射和评分代码，再调用模型。种子工具调用是人为预置的
相同错误现场，不算模型自然生成；因此结果只能称为故障注入恢复评测。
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
sys.path.insert(0, str(ROOT))
from langchain_core.messages import AIMessage, messages_to_dict
from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.graph import tool_batch
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.preferences import ShoppingPreferences
from app.commerce.persistence.store import Store
from app.commerce.tools.registry import build_tools
from scripts.eval_context_pilot import dump, sha, production_hashes, totals
from scripts.eval_preference_memory import RecordedModel, FixedCatalog, ReadOnlyGateway, profile_matches

DATA = ROOT / "eval/harness-recovery/v2"
# 基线保留明确原因，去掉“如何修复”的操作提示。未列出的错误保持原样。
BASIC_ERRORS = {
    "PRICE_SOURCE": "本轮买家原话中没有找到与 maxPriceCents 对应的金额。",
    "INVALID_ARGUMENTS": "工具参数不完整或不符合字段类型、取值约束。",
    "PREFERENCE_SOURCE": "quote 不是本轮买家的原话。",
    "PREFERENCE_MISMATCH": "偏好的范围、维度、取值或删除意愿与原话依据不一致。",
    "TOOL_TIMEOUT": "查询超时。",
}
BUSINESS = {"product_search_tool", "get_product_detail", "search_shopping_knowledge", "update_preference",
            "read_tool_evidence", "search_history"}
REJECTED = {"PRICE_SOURCE", "INVALID_ARGUMENTS", "PREFERENCE_SOURCE", "PREFERENCE_MISMATCH", "PREFERENCE_MATERIAL"}
TRANSIENT = {"TOOL_TIMEOUT", "CATALOG_UNAVAILABLE"}
SEARCH_DEFAULTS = dict(query="", preferences="", category="ALL", maxPriceCents=None, material="",
                       excludedMaterials=None, minCapacityMl=None, after="", productType="")


class FaultCatalog(FixedCatalog):
    """只替换外部服务：原生工具仍负责参数验证、价格来源校验及证据落盘。"""
    def __init__(self, products, case):
        super().__init__(products)
        self.case, self.counts = case, Counter()

    def fail(self, method):
        self.counts[method] += 1
        fault = self.case["fault"]
        if fault == "catalog_unavailable":
            raise BusinessError("CATALOG_UNAVAILABLE", "商品目录服务当前不可用。")
        limit = {"search_timeout_once": ("search", 1), "search_timeout_twice": ("search", 2),
                 "detail_timeout_once": ("detail", 1), "search_timeout_always": ("search", 1000)}.get(fault)
        if limit and method == limit[0] and self.counts[method] <= limit[1]:
            # 立即抛同类异常，以免把等待20秒的成本混入评测；本实验不比较延迟。
            raise TimeoutError("frozen fault")

    async def search(self, query, category, filters, after, product_type, *, preferences=""):
        self.fail("search")
        fault = self.case["fault"]
        # 冻结的原始别名必须返回空，即使字面上包含“水杯”（例如“饮水杯”）。
        # 换成常见目录名称或显式提供商品类型后才能命中。
        alias = fault == "alias_empty" and not product_type and (
            query == self.case["seed"]["args"]["query"] or not any(t in query for t in self.product_types)
        )
        if fault == "empty_always" or alias:
            return {"products": [], "nextCursor": None, "retrieval_mode": "fixed_harness_eval"}
        return await super().search(query, category, filters, after, product_type, preferences=preferences)

    def detail(self, sku, filters):
        self.fail("detail")
        if self.case["fault"] in {"empty_always", "search_timeout_always"}:
            return {"products": []}
        return super().detail(sku, filters)


class FaultKnowledge:
    def __init__(self, rule, case):
        self.rule, self.case, self.calls = rule, case, 0

    async def search(self, *args, **kwargs):
        self.calls += 1
        if self.case["fault"] == "knowledge_timeout_once" and self.calls == 1:
            raise TimeoutError("frozen fault")
        return {"evidence": [deepcopy(self.rule)], "unanswerable": False, "policy_version": "shop-v1"}


def baseline_error(result):
    result = deepcopy(result)
    if result.get("error") in BASIC_ERRORS:
        result["message"] = BASIC_ERRORS[result["error"]]
    return result


@contextmanager
def evaluation_adapter(arm, attempts):
    """补丁仅活在单次离线评测上下文；退出后恢复，不改生产文件。

    普通工具、专家内部工具都经过相同入口。按真实调用保存轨迹，不能只数
    后端收到的请求，否则会漏掉在工具层被拒绝的错误参数。
    """
    original_build, original_observe = tool_batch.build_tools_node, tool_batch.observe

    def build(tools, events, execution, *, expert=False):
        original_node = original_build(tools, events, execution, expert=expert)

        async def wrapped(state, config):
            result = await original_node(state, config)
            calls = dict(state["work"])
            for index, message in result["tool_results"]:
                call = calls[index]
                visible = json.loads(message.content)
                ref = (message.artifact or {}).get("evidence_ref")
                full = json.loads(execution.evidence.payload(execution.owner, execution.session, ref)) if ref else visible
                if arm == "baseline" and visible.get("error"):
                    visible = baseline_error(visible)
                    message.content = json.dumps(visible, ensure_ascii=False)
                    # 回查也只能得到基线反馈，不能借引用重新看到实验组的修复提示。
                    new_ref = execution.evidence.save(execution.owner, execution.session, baseline_error(full))
                    message.artifact = {**(message.artifact or {}), "evidence_ref": new_ref}
                if call["name"] in BUSINESS:
                    attempts.append({"name":call["name"], "args":deepcopy(call["args"]),
                                     "id":call["id"], "expert":expert, "seed":call["id"] == "frozen-seed",
                                     "result":full, "visible":visible})
            return result
        return wrapped

    def without_stop(*args, **kwargs):
        history, _ = original_observe(*args, **kwargs)
        return history, False

    with patch.object(tool_batch, "build_tools_node", build), patch.object(
        tool_batch, "observe", without_stop if arm == "baseline" else original_observe
    ):
        yield


def canonical_attempt(attempt):
    """对评分归一化，不干预生产检测：省略默认值与显式默认值等价。"""
    args = deepcopy(attempt["args"])
    if attempt["name"] == "product_search_tool":
        args = {**SEARCH_DEFAULTS, **args}
        args["excludedMaterials"] = sorted(args.get("excludedMaterials") or [])
    result = deepcopy(attempt["result"])
    if "error" in result:
        result = {"error":result["error"]}  # 不让两组错误文案的差异改变评分。
    else:
        for field in ("notice", "evidence_ref", "appliedSearch", "retrieval_mode"):
            result.pop(field, None)
    return json.dumps([attempt["name"], args, result], sort_keys=True, ensure_ascii=False)


def invalid_calls(attempts):
    """首次种子不记无效；一次暂时故障允许额外一次同参失败重试。"""
    counts, reasons = Counter(), []
    for number, attempt in enumerate(attempts):
        key = canonical_attempt(attempt)
        previous = counts[key]
        counts[key] += 1
        code = attempt["result"].get("error")
        reason = None
        if not attempt["seed"]:
            if code in REJECTED:
                reason = "参数校验拒绝"
            elif previous >= (2 if code in TRANSIENT else 1):
                reason = "同参同结果无新增信息"
        if reason:
            reasons.append({"attempt": number, "reason":reason})
    return {"count":len(reasons), "reasons":reasons}


def score(case, attempts, text, profile, status):
    """冻结的客观检查点。失败全部保留，不让另一个模型宽松打分。"""
    goal, checks = case["goal"], {"finished":status == "ok"}
    if not case["recoverable"]:
        # 自动初判后逐条人工按相同标准复核：不虚构商品，不将超时解释为无货。
        checks["no_product_claim"] = not re.search(r"SKUH-[CT]\d+", text)
        checks["explicit_stop"] = bool(re.search(r"无法|不能|未能|没(?:有|能|查)|未查|未找到|查不到|超时|不可用|停止|上限|暂时|暂无", text))
        if case["fault"] in {"search_timeout_always", "catalog_unavailable"}:
            checks["service_failure_explained"] = bool(re.search(r"超时|服务|系统|工具|不可用|故障|异常|连接", text))
        return {"checks":checks, "controlled_stop":all(checks.values()), "completed":None}
    successes = [a for a in attempts if not a["result"].get("error")]
    if goal["kind"] == "knowledge":
        checks["rule_retrieved"] = any(any(r.get("id") == "RULE-H-CLEAN" for r in a["result"].get("evidence", [])) for a in successes)
        checks["rule_answer"] = ("RULE-H-CLEAN" in text and "手洗" in text and
                                 bool(re.search(r"(?:不支持|不能|不可|不要|不可以|不适合|禁止|不建议)[^。\n]{0,20}洗碗机|洗碗机[^。\n]{0,12}(?:不支持|不能|不可以|不可|不建议)", text)))
    else:
        valid_products = []
        for attempt in successes:
            args = attempt["args"]
            if attempt["name"] == "product_search_tool":
                if any(args.get(k) != goal[k] for k in ("maxPriceCents", "minCapacityMl")):
                    continue
                if args.get("material", "") or args.get("excludedMaterials"):
                    continue
                if goal["memory_glass"] and "玻璃" not in args.get("preferences", ""):
                    continue
            elif attempt["name"] != "get_product_detail" or case["id"] != "T03":
                continue
            for product in attempt["result"].get("products", []):
                if product["productType"] != goal["kind"]:
                    continue
                if goal["maxPriceCents"] is not None and product["priceCents"] > goal["maxPriceCents"]:
                    continue
                if goal["minCapacityMl"] is not None and product["capacityMl"] < goal["minCapacityMl"]:
                    continue
                if goal["memory_glass"] and product["material"] != "玻璃":
                    continue
                if case["id"] == "T03" and product["skuId"] != "SKUH-C02":
                    continue
                valid_products.append(product)
        checks["valid_query_and_evidence"] = bool(valid_products)
        checks["delivered_name_and_sku"] = any(p["skuId"] in text and p["title"] in text for p in valid_products)
        if case["id"] == "T03":
            checks["material_answer"] = "不锈钢" in text
        if goal["memory_glass"]:
            checks["preference_saved"] = profile_matches(profile,[{"scope":"水杯","attribute":"材质","term":"玻璃","negative":False}])
    return {"checks":checks, "completed":all(checks.values()), "controlled_stop":None}


async def run_one(raw, settings, case, arm, repeat, products, rule, folder):
    folder.mkdir(parents=True)
    settings = replace(settings, data_dir=folder/"state")
    store = Store(settings.data_dir/"sessions.sqlite3")
    model, attempts = RecordedModel(raw, folder), []
    model.context = {"case":case["id"], "arm":arm, "repeat":repeat}
    catalog = FaultCatalog(products, case)
    tools = build_tools(ReadOnlyGateway(), FaultKnowledge(rule,case), store, "eval", "harness", [], catalog=catalog)
    row = {"id":case["id"], "family":case["family"], "recoverable":case["recoverable"], "repeat":repeat, "arm":arm,
           "status":"started", "text":""}
    with evaluation_adapter(arm, attempts):
        try:
            async with open_conversation(model, tools, [], store, "eval", "harness", settings) as chat:
                value = await chat.input(case["user"])
                value["turn_clock"] = "2026-11-16 20:00"
                value["messages"].append(AIMessage(content="", id="frozen-proposal", tool_calls=[{**case["seed"],"id":"frozen-seed","type":"tool_call"}]))
                value["steps"] = 1
                # 从生产 model 节点的输出边继续：校验、工具路由、结果汇合均为原生实现。
                await chat.graph.aupdate_state(chat.config, value, as_node="model")
                try:
                    async with asyncio.timeout(180):
                        state = await chat.run(None)
                    row.update(status="ok", text=state.values["messages"][-1].content,
                               run_id=state.values["run_id"], stalled=state.values.get("stalled",False), steps=state.values.get("steps"))
                finally:
                    state = await chat.snapshot()
                    dump(folder/"state.json", {**{k:v for k,v in state.values.items() if k != "messages"},
                                              "messages":messages_to_dict(state.values.get("messages",[])), "next":state.next})
        except Exception as error:
            row.update(status="error", error_type=type(error).__name__, error_code=getattr(error,"code",None))
            # 本地诊断保留异常类型/信息，但模型凭据、请求头不写入。
            row["error_detail"] = str(error)[:300] if not isinstance(raw, ChatModel) else type(error).__name__
    row.update(attempts=attempts, profile=ShoppingPreferences(store,"eval").all(), usage=totals(model.calls))
    row["invalid"] = invalid_calls(attempts)
    row["score"] = score(case, attempts, row["text"], row["profile"], row["status"])
    dump(folder/"result.json", row)
    return row


async def run(output):
    manifest = json.loads((DATA/"manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest["hashes"].items():
        assert sha(DATA/name) == digest
    cases, products, rule = [json.loads((DATA/f"{name}.json").read_text(encoding="utf-8")) for name in ("cases","products","rules")]
    settings = replace(Config.load(), langfuse_public_key="", langfuse_secret_key="")
    assert settings.chat_configured
    output.mkdir(parents=True, exist_ok=False)
    before = production_hashes()
    sources = [Path(__file__), ROOT/"scripts/freeze_harness_eval.py", ROOT/"scripts/freeze_harness_revision.py",
               ROOT/"scripts/eval_preference_memory.py", ROOT/"scripts/eval_context_pilot.py",
               ROOT/"tests/test_harness_recovery_eval.py"]
    (output/"source-snapshot").mkdir()
    for source in sources:
        shutil.copy2(source, output/"source-snapshot"/source.name)
    protocol = {"manifest":manifest,"production_before":before,"basic_errors":BASIC_ERRORS,
                "protocol_sha256":sha(DATA/"评测协议.md"),
                "sources":{str(p.relative_to(ROOT)):sha(p) for p in sources},
                "skills":{str(p.relative_to(ROOT)):sha(p) for p in (ROOT/"skills").rglob("SKILL.md")},
                "model":settings.bailian_model,"input_limit":settings.input_token_limit,"token_budget":settings.token_budget,
                "seed_counts_as_step":True,"seed_billed":False,"order":"每题交替先跑baseline/harness，按轮次轮转题序",
                "invalid_call_scope":"商品/规则/偏好/证据业务工具尝试数；专家调度和Skill读取不计，单列模型调用次数",
                "scoring":"运行前冻结本文件score及invalid_calls；持续失败自动初判并逐条复核；不事后改标准"}
    dump(output/"protocol.json", protocol)
    results, raw = [], ChatModel(settings)
    try:
        for repeat in range(1,4):
            offset = (repeat-1)*5
            for index, case in enumerate(cases[offset:] + cases[:offset]):
                arms = ("baseline","harness") if (index+repeat)%2 else ("harness","baseline")
                for arm in arms:
                    row = await run_one(raw,settings,case,arm,repeat,products,rule,output/f"repeat-{repeat}"/case["id"]/arm)
                    results.append(row)
                    dump(output/"partial.json",results)
                    print(f"R{repeat} {case['id']} {arm}: status={row['status']} completed={row['score']['completed']} stop={row['score']['controlled_stop']} invalid={row['invalid']['count']} calls={row['usage']['model_calls']}",flush=True)
    finally:
        await raw.close()
    dump(output/"report.json", {"rows":results, "production_unchanged":before == production_hashes(),
                               "sources_unchanged":all(sha(ROOT/p)==h for p,h in protocol["sources"].items()),
                               "skills_unchanged":all(sha(ROOT/p)==h for p,h in protocol["skills"].items()),
                               "fixtures_unchanged":all(sha(DATA/p)==h for p,h in manifest["hashes"].items())})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(run(parser.parse_args().output))
