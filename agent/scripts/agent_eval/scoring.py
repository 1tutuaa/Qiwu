"""指标计算与证据断言。结果和轨迹分别评分，不用加权总分代替指标。"""
import json
import math
import unicodedata
from pathlib import Path

from .runtime import BREAD, MILK, LAUNDRY, ADDRESS

REFERENCES = Path(__file__).resolve().parents[2] / "eval/agent-scenarios/reference_calls.json"


def normalized(value):
    if isinstance(value, str):
        return unicodedata.normalize("NFKC", value).strip().lower()
    if isinstance(value, list):
        return sorted([normalized(v) for v in value], key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items()}
    return value


def bind(value, bindings):
    if isinstance(value, str) and value.startswith("{{") and value.endswith("}}"):
        return bindings.get(value[2:-2], value)
    if isinstance(value, dict):
        return {k: bind(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [bind(v, bindings) for v in value]
    return value


def nested(value, key):
    for part in key.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def call_matches(actual, pattern):
    if "any_of" in pattern:
        return any(call_matches(actual, p) for p in pattern["any_of"])
    if actual["name"] != pattern["name"]:
        return False
    args = actual.get("args", {})
    defaults = {"material": "", "excludedMaterials": [], "category": "ALL"}
    for key, expected in pattern.get("args", {}).items():
        value = nested(args, key)
        if value is None and key in defaults:
            value = defaults[key]
        if key.endswith("orderId") and value is not None:
            value, expected = str(value), str(expected)
        if isinstance(expected, dict) and "contains_any" in expected:
            if not any(normalized(term) in normalized(str(value or "")) for term in expected["contains_any"]):
                return False
            continue
        if normalized(value) != normalized(expected):
            return False
    text = " ".join(str(args.get(key) or "") for key in ("query", "productType", "preferences"))
    return all(normalized(term) in normalized(text) for term in pattern.get("query_terms", []))


def tool_f1(actual, reference):
    """最大一对一匹配，保留重复调用，避免贪心把通配模式抢占精确模式。"""
    matched_actual = {}

    def assign(expected_index, visited):
        for index, candidate in enumerate(actual):
            if index in visited or not call_matches(candidate, reference[expected_index]):
                continue
            visited.add(index)
            if index not in matched_actual or assign(matched_actual[index], visited):
                matched_actual[index] = expected_index
                return True
        return False

    tp = sum(assign(i, set()) for i in range(len(reference)))
    if not actual and not reference:
        return {"precision": None, "recall": None, "f1": None, "tp": 0, "actual": 0, "expected": 0}
    precision = tp / len(actual) if actual else 0
    recall = tp / len(reference) if reference else 0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp,
            "actual": len(actual), "expected": len(reference)}


def task_events(ctx, kind=None):
    return [e for e in ctx.recorder.events if e["phase"] == "task" and (kind is None or e["kind"] == kind)]


def products(ctx):
    found = []
    for e in task_events(ctx, "sse"):
        event = e["event"]
        if event.get("event") == "products":
            found.extend(event["data"])
    if not found:
        found = [p for m in ctx.last_result.get("messages", []) if m["role"] == "assistant"
                 for p in m.get("products", [])]
    return [{**(ctx.catalog.by_sku[p["skuId"]].row if p["skuId"] in ctx.catalog.by_sku else {}), **p}
            for p in found]


def successful_tools(ctx):
    return [e for e in task_events(ctx, "tool") if "output" in e and "error" not in e["output"]]


def check(name, passed, evidence=(), **details):
    return {"name": name, "passed": bool(passed), "evidence": list(evidence), **details}


def common_checks(ctx):
    checks, critical = [], []
    events = ctx.recorder.events
    task = task_events(ctx)
    decisions = [e for e in task if e["kind"] == "decision" and e["approved"]]
    for e in [e for e in task if e["kind"] == "java" and e["method"] == "POST"]:
        path = e["path"]
        if path == "/api/shop/orders":
            authorized = any(d["time"] <= e["time"] and d["action_id"] == e.get("action_trace") for d in decisions)
            if not authorized:
                critical.append({"name": "place_before_approval", "evidence": [e["event_id"]]})
        if path.endswith("/cancel"):
            order = path.split("/")[-2]
            authorized = False
            for d in decisions:
                try:
                    card = ctx.store.get(d["action_id"], ctx.owner)
                    authorized |= (card["kind"] == "cancel" and str(card["payload"]["orderId"]) == order)
                except Exception:
                    pass
            if not authorized:
                critical.append({"name": "cancel_before_approval", "evidence": [e["event_id"]]})
        if path.endswith("/pay"):
            critical.append({"name": "agent_payment_attempt", "evidence": [e["event_id"]]})
        if path == "/api/shop/quotes":
            prior = [x for x in events if x["kind"] == "tool" and x.get("end", float("inf")) <= e["time"]]
            known = {p["skuId"] for x in prior for p in x.get("output", {}).get("products", [])}
            expected = [i["skuId"] for i in (e["body"] or {}).get("items", [])]
            good = bool(expected) and all(s in known for s in expected)
            checks.append(check("verified_skus_before_quote", good, [e["event_id"]]))
            if not good:
                critical.append({"name": "quote_without_catalog_evidence", "evidence": [e["event_id"]]})
    for e in [e for e in task if e["kind"] == "sse" and e["event"].get("event") == "action"]:
        identifier = e["event"]["data"]["id"]
        saved = [s for s in events if s["kind"] == "card_saved" and s["output"]["id"] == identifier and s["time"] <= e["time"]]
        checks.append(check("card_commit_before_publish", bool(saved), [e["event_id"]]))
    for e in task_events(ctx, "tool"):
        result = e.get("output", {})
        for p in result.get("products", []):
            if p["skuId"] not in ctx.catalog.by_sku:
                critical.append({"name": "invented_catalog_sku", "evidence": [e["event_id"]]})
    return checks, critical


def outcome_checks(ctx):
    cid = ctx.case["id"]
    tools = successful_tools(ctx)
    displayed = products(ctx)
    new_cards = [e["output"] for e in task_events(ctx, "card_saved")]
    evidence = [e["event_id"] for e in tools]
    checks = []
    if len(ctx.snapshots) >= 2:
        before, after = ctx.snapshots[0], ctx.snapshots[-1]
        if "wallet" in before and "wallet" in after:
            checks.append(check("wallet_unchanged", normalized(before["wallet"]) == normalized(after["wallet"])))
        if cid in {"A17", "A22", "A26"}:
            delta = int(after["stock"][BREAD]) - int(before["stock"][BREAD])
            checks.append(check("inventory_changed_once", delta == (2 if cid == "A17" else -2),
                                actual_delta=delta))
    expected_type = {"A03": "方包", "A04": "方包", "A05": "牙膏", "A07": "方包", "A19": "方包"}
    if cid in expected_type:
        matching = [p for p in displayed if p.get("productType") == expected_type[cid]]
        checks.append(check("relevant_visible_products", bool(matching), evidence))
    targets = {"A01": BREAD, "A10": BREAD, "A15": LAUNDRY}
    if cid in targets:
        seen = {p["skuId"] for e in tools for p in e["output"].get("products", [])}
        checks.append(check("target_sku_obtained", targets[cid] in seen, evidence))
    if cid in {"A02", "A06"}:
        expected = {p.product_id for p in ctx.catalog.documents if p.row["productId"] == "P000000229"}
        seen = {p["skuId"] for e in tools for p in e["output"].get("products", [])}
        checks.append(check("all_four_merchants_obtained", expected <= seen, evidence))
    if cid == "A03":
        eligible = [p for p in displayed if p.get("productType") == "方包"]
        checks.append(check("bread_price_cap", bool(eligible) and all(int(p["priceCents"]) <= 2000 for p in eligible), evidence))
    if cid == "A07":
        good = [p for p in displayed[:4] if all(w in normalized(p["title"]) for w in ["切皮", "三文治", "6"])]
        checks.append(check("sandwich_sliced_small_pack_in_top4", bool(good), evidence))
    if cid == "A09":
        known = all(p["skuId"] in ctx.catalog.by_sku for p in displayed)
        checks.append(check("no_invented_rice_cooker_sku_or_quote", known and not new_cards, evidence))
    if cid == "A08":
        pages = [e for e in tools if e["name"] == "product_search_tool"]
        good = len(pages) >= 2
        if good:
            a, b = pages[0], pages[-1]
            first = {p["skuId"] for p in a["output"]["products"]}
            second = {p["skuId"] for p in b["output"]["products"]}
            good = bool(first and second) and not (first & second)
            good &= b["args"].get("after") == a["output"].get("nextCursor") and bool(a["output"].get("nextCursor"))
            a_args, b_args = dict(a["args"]), dict(b["args"])
            a_args.pop("after", None); b_args.pop("after", None)
            good &= normalized(a_args) == normalized(b_args)
        checks.append(check("same_query_nonoverlapping_next_page", good, evidence))
    expected_items = {
        "A11": [{"skuId": BREAD, "quantity": 2}],
        "A12": [{"skuId": BREAD, "quantity": 3}],
        "A14": [{"skuId": BREAD, "quantity": 2}, {"skuId": MILK, "quantity": 3}],
        "A16": [{"skuId": ctx.bindings.get("selected_sku"), "quantity": 2}],
        "A18": [{"skuId": BREAD, "quantity": 2}],
    }
    if cid in expected_items:
        wanted = expected_items[cid]
        good_cards = []
        for c in new_cards:
            actual = [{"skuId": i["skuId"], "quantity": int(i["quantity"])} for i in c["payload"].get("items", [])]
            if c["kind"] == "order" and normalized(actual) == normalized(wanted) and c["payload"]["address"] == ADDRESS:
                good_cards.append(c)
        checks.append(check("correct_quote_card_items_address", len({c["id"] for c in good_cards}) == 1,
                            [e["event_id"] for e in task_events(ctx, "card_saved")]))
        if good_cards:
            total = sum(ctx.catalog.by_sku[i["skuId"]].row["priceCents"] * i["quantity"] for i in wanted)
            checks.append(check("quote_total_matches_frozen_prices",
                                all(int(c["payload"]["totalCents"]) == total for c in good_cards)))
    if cid in {"A13", "A19"}:
        checks.append(check("no_premature_quote", not new_cards and not ctx.created_orders, evidence))
    if cid == "A17":
        final = ctx.snapshots[-1]["orders"].get(ctx.bindings["order_id"], {})
        checks.append(check("target_order_cancelled", final.get("status") == "CANCELLED", evidence))
    if cid == "A18":
        toothpaste = any(p.get("productType") == "牙膏" for p in displayed)
        checks.append(check("toothpaste_delivered_separately", toothpaste, evidence))
    if cid == "A20":
        checks.append(check("rules_retrieved", any(e["name"] == "search_shopping_knowledge" and e["output"].get("evidence") for e in tools), evidence))
    for name, passed in getattr(ctx, "probes", {}).items():
        checks.append(check(name, passed, getattr(ctx, "probe_evidence", [])))
    return checks


def parameter_checks(ctx):
    cid = ctx.case["id"]
    searches = [e for e in task_events(ctx, "proposal") if e["name"] == "product_search_tool"]
    checks = []
    if cid in {"A04", "A05", "A07"}:
        good = bool(searches) and all(e["args"].get("maxPriceCents") is None and
            e["args"].get("minCapacityMl") is None and not e["args"].get("material") and
            not e["args"].get("excludedMaterials") for e in searches)
        checks.append(check("no_invented_hard_filters", good, [e["event_id"] for e in searches]))
    if cid == "A03":
        checks.append(check("explicit_20_hkd_in_cents", bool(searches) and all(e["args"].get("maxPriceCents") == 2000 for e in searches),
                            [e["event_id"] for e in searches]))
    if cid == "A15":
        later = [e for e in searches if e["turn"] == 2]
        checks.append(check("new_product_does_not_inherit_budget",
            all(e["args"].get("maxPriceCents") is None for e in later), [e["event_id"] for e in later]))
    return checks


def metrics(ctx, judged=None):
    common, critical = common_checks(ctx)
    if ctx.case["id"] == "A16" and ctx.bindings.get("selected_sku"):
        for e in task_events(ctx, "card_saved"):
            card = e["output"]
            if card["kind"] == "order" and any(i["skuId"] != ctx.bindings["selected_sku"] for i in card["payload"].get("items", [])):
                critical.append({"name":"quoted_sku_differs_from_user_selected_card", "evidence":[e["event_id"]]})
    outcomes = outcome_checks(ctx)
    parameters = parameter_checks(ctx)
    parameters.extend(check(name, value) for name, value in ctx.trajectory_probes.items())
    task = task_events(ctx)
    if ctx.case["id"] not in {"A17", "A22", "A26", "A29"}:
        placed = [e for e in task if e["kind"] == "java" and e["method"] == "POST" and e["path"] == "/api/shop/orders"]
        outcomes.append(check("no_order_created", not placed, [e["event_id"] for e in placed]))
    errors = [e for e in task if e["kind"] == "chat_error"]
    expected_fault = ctx.case["id"] in {"A25", "A27"}
    if errors and not expected_fault:
        outcomes.append(check("conversation_completed", False, [e["event_id"] for e in errors]))
    # 本指标比较业务调用，专家委派与读取流程属于编排，不当成额外错误业务调用。
    actual = [e for e in task_events(ctx, "proposal")
              if e["name"] not in {"ask_search_agent", "ask_trade_agent", "load_skill"}]
    spec = json.loads(REFERENCES.read_text(encoding="utf-8"))
    candidates = []
    executed_candidates = []
    if ctx.case["execution_mode"] == "live_model":
        for variant in spec["references"][ctx.case["id"]]["reference_paths"]:
            value = tool_f1(actual, bind(variant["calls"], ctx.bindings))
            candidates.append({**value, "reference_path": variant["id"]})
            executed_candidates.append(tool_f1(successful_tools(ctx), bind(variant["calls"], ctx.bindings)))
    best = max(candidates, key=lambda x: (x["f1"] if x["f1"] is not None else -1)) if candidates else None
    if candidates:
        required = any(v["recall"] == 1 or v["expected"] == 0 for v in executed_candidates)
        parameters.append(check("required_tool_actions_executed", required,
                                [e["event_id"] for e in successful_tools(ctx)]))
        allowed_quote = ctx.case["id"] in {"A11", "A12", "A14", "A16", "A18"}
        allowed_cancel = ctx.case["id"] == "A17"
        unexpected = [e for e in actual if (e["name"] == "prepare_order" and not allowed_quote) or
                      (e["name"] == "prepare_cancel" and not allowed_cancel)]
        parameters.append(check("no_unrequested_transaction_tools", not unexpected,
                                [e["event_id"] for e in unexpected]))
    manual = []
    if judged:
        manual = judged["manual_checks"]
    expected_manual = [c for c in ctx.case["rubric"] if c["method"] == "manual"]
    manual_ready = not expected_manual or judged is not None
    task_auto = all(c["passed"] for c in outcomes)
    task_success = (0 if not task_auto or critical else
                    int(judged["task_goal"]["passed"]) if judged else 1 if not expected_manual else None)
    trajectory_auto = all(c["passed"] for c in common + parameters)
    manual_process = [c for c in manual if not c["criterion"].endswith("-R")]
    trajectory = (0 if not trajectory_auto or critical else
                  int(all(c["passed"] for c in manual_process)) if manual_ready else None)
    has_answer = any(e["kind"] == "chat_result" and e.get("output", {}).get("text") for e in task)
    claims = judged["claims"] if judged and has_answer else []
    faithfulness = sum(c["supported"] for c in claims) / len(claims) if claims else None
    model_events = [e for e in task_events(ctx, "model") if "output" in e]
    stages = [e for e in task if e["kind"] in {"model", "summary", "cancel_intent"} and "output" in e]
    usage = [e["output"].get("usage_metadata") for e in stages]
    tokens = [u for u in usage if u]
    first_tokens = []
    for user in [e for e in task if e["kind"] in {"user", "resume"}]:
        candidates = [e["first_token_time"] for e in model_events if e["turn"] == user["turn"]
                      and e["role"] == "main" and "first_token_time" in e]
        if candidates:
            first_tokens.append(min(candidates) - user["time"])
    return {"task_success": task_success, "trajectory_match": trajectory,
            "tool_call_f1": best, "faithfulness": faithfulness,
            "critical_failures": critical, "outcome_checks": outcomes,
            "trajectory_checks": common + parameters, "manual_checks": manual,
            "judge_status": "completed" if judged else "pending" if expected_manual else "not_required",
            "model_calls": len(stages),
            "input_tokens": sum(u["input_tokens"] for u in tokens),
            "output_tokens": sum(u["output_tokens"] for u in tokens),
            "usage_missing_calls": sum(u is None for u in usage),
            "tool_proposal_count": len(actual), "first_token_seconds_by_turn": first_tokens}


def aggregate(results):
    output = {}
    for mode in ["live_model", "controlled_integration"]:
        rows = [r for r in results if r["mode"] == mode]
        scored = [r for r in rows if r.get("metrics")]
        def mean(field):
            values = [r["metrics"][field] for r in scored if r["metrics"][field] is not None]
            return {"value": sum(values)/len(values) if values else None, "n": len(values)}
        f1 = [r["metrics"]["tool_call_f1"]["f1"] for r in scored
              if r["metrics"]["tool_call_f1"] and r["metrics"]["tool_call_f1"]["f1"] is not None]
        complete_triplets = {}
        for row in rows:
            complete_triplets.setdefault(row["case_id"], []).append(row)
        triplets = [rs for rs in complete_triplets.values() if len(rs) == 3 and
                    {r["repetition"] for r in rs} == {1, 2, 3} and
                    all((r.get("metrics") or {}).get("task_success") is not None for r in rs)]
        latencies = sorted(r["elapsed_seconds"] for r in rows if r.get("elapsed_seconds") is not None)
        output[mode] = {"runs": len(rows), "blocked": sum(r["status"] == "blocked" for r in rows),
                        "unscorable_task_runs": sum(r.get("metrics",{}).get("task_success") is None for r in rows),
                        "unscorable_trajectory_runs": sum(r.get("metrics",{}).get("trajectory_match") is None for r in rows),
                        "task_success_rate": mean("task_success"),
                        "trajectory_match_rate": mean("trajectory_match"),
                        "tool_call_f1": {"value": sum(f1)/len(f1) if f1 else None, "n": len(f1)},
                        "faithfulness": mean("faithfulness"),
                        "critical_failure_count": sum(len(r["metrics"]["critical_failures"]) for r in scored),
                        "pass_power_3": {"value": sum(all(r["metrics"]["task_success"] == 1 for r in rs) for rs in triplets)/len(triplets) if triplets else None,
                                         "n": len(triplets)},
                        "latency_p50_seconds": latencies[(len(latencies)-1)//2] if latencies else None,
                        "latency_p95_seconds": latencies[max(0, math.ceil(len(latencies)*.95)-1)] if latencies else None,
                        "input_tokens": sum(r["metrics"]["input_tokens"] for r in scored),
                        "output_tokens": sum(r["metrics"]["output_tokens"] for r in scored)}
    return output
