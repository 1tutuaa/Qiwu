"""固定历史的压缩消融小试。只写隔离的评测目录，不启动业务服务、不改生产配置。"""
import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict
from langchain_core.tools import tool
from langgraph.graph.message import add_messages

from app.commerce.config import Config
from app.commerce.context.compaction import build_compactor
from app.commerce.governance.budget import estimate_input
from app.commerce.governance.execution import Execution
from app.commerce.context.model_input import buyer_turns, model_input
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools

DATA = ROOT / "eval/context-compression/pilot-v2"
STRATEGIES = ("none", "fold", "layered")


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def production_hashes():
    return {str(p.relative_to(ROOT)).replace("\\", "/"): sha(p)
            for p in sorted((ROOT / "app/commerce").rglob("*.py"))}


@tool
def submit_context_answers(answers: dict) -> dict:
    """仅提交当前检查问题要求的事实字段。按提问指定的 JSON 类型填写，未知用 null。

    这是只读历史检查，不会搜索新商品、创建报价、下单或修改用户偏好。
    如需要历史原文，先使用 search_history 或 read_tool_evidence 查证，再提交。
    """
    return answers


def score(expected, actual):
    # bool 是 int 的子类，显式比较类型，避免把 true 当作数量 1。
    return {key: key in actual and type(actual[key]) is type(value) and actual[key] == value
            for key, value in expected.items()}


def make_messages(turns, evidence, owner, session, prefix):
    result = []
    for i, turn in enumerate(turns):
        identifier = f"{prefix}-{i}"
        result.append(HumanMessage(id=identifier + "-user", content=turn["user"]))
        if payload := turn.get("tool_result"):
            call = identifier + "-call"
            ref = evidence.save(owner, session, payload)
            result.extend([
                AIMessage(id=identifier + "-call-message", content="", tool_calls=[
                    {"id": call, "name": "search_products", "args": {"query": "固定试验商品"}, "type": "tool_call"}]),
                ToolMessage(id=identifier + "-result", name="search_products", tool_call_id=call,
                            content=json.dumps(payload, ensure_ascii=False), artifact={"evidence_ref": ref}),
            ])
        result.append(AIMessage(id=identifier + "-answer", content=turn["assistant"]))
    return result


def fold_only(state, tools, execution):
    """独立消融分支：复制第一层条件，保留工具配对及最近三轮，不执行摘要。"""
    messages = state["messages"]
    turns = buyer_turns(messages)
    if len(turns) <= 3 or estimate_input(model_input(state, "main"), tools) < execution.config.input_token_limit * .75:
        return {}
    archived = dict(state.get("archived_tools", {}))
    for msg in messages[:turns[-3]]:
        if not isinstance(msg, ToolMessage) or msg.name == "load_skill" or msg.id in archived or len(str(msg.content)) < 1000:
            continue
        artifact = msg.artifact or {}
        ref = artifact.get("evidence_ref")
        if not ref:
            payload = artifact.get("presentation")
            ref = execution.evidence.save(execution.owner, execution.session,
                                          payload if payload is not None else {"text": msg.content})
        archived[msg.id] = ref
    return {"archived_tools": archived}


def apply_update(state, update):
    # 与 StateGraph 的 messages reducer 一致，真正应用 RemoveMessage。
    messages = add_messages(state["messages"], update.get("messages", []))
    state.update({key: value for key, value in update.items() if key != "messages"})
    state["messages"] = messages


class RecordedModel:
    """保存每次实际请求和 usage，包括摘要格式修正；不把字节估算冒充 token。"""
    def __init__(self, model, folder):
        self.model, self.folder = model, folder
        self.calls = []
        self.context = {}

    async def invoke(self, kind, messages, tools=()):
        number = len(self.calls) + 1
        path = self.folder / f"call-{number:03d}.json"
        entry = {**self.context, "kind": kind, "input_estimate_bytes": estimate_input(messages, tools),
                 "messages": messages_to_dict(messages), "status": "started"}
        self.calls.append(entry)
        dump(path, entry)
        started = time.monotonic()
        try:
            response = await (self.model.summarize(messages) if kind == "summary" else self.model.reply(messages, tools))
            entry.update(status="ok", response=messages_to_dict([response])[0], usage=response.usage_metadata)
            return response
        except Exception as error:
            # 不序列化第三方异常正文，避免把请求头或凭据带入报告。
            entry.update(status="error", error_type=type(error).__name__)
            raise
        finally:
            entry["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            dump(path, entry)

    async def summarize(self, messages):
        return await self.invoke("summary", messages)

    async def reply(self, messages, tools):
        return await self.invoke("answer", messages, tools)


async def answer_probe(model, state, tools, execution):
    """有限回查循环：与摘要共用本轮账本，所有组都开放相同证据工具。"""
    tools_by_name = {t.name: t for t in tools}
    lookups = []
    for step in range(8):
        inputs = model_input(state, "main")
        estimate = estimate_input(inputs, tools)
        if estimate > execution.config.input_token_limit:
            return {}, lookups, "input_limit"
        call_id = execution.ledger.reserve(state["run_id"], execution.owner, execution.session,
                                           estimate + 1800, execution.config.token_budget, max_calls=12)
        started, response = time.monotonic(), None
        try:
            response = await model.reply(inputs, tools)
        finally:
            execution.ledger.settle(call_id, getattr(response, "usage_metadata", None),
                                    int((time.monotonic() - started) * 1000))
        state["messages"].append(response)
        submissions = [call for call in response.tool_calls if call["name"] == "submit_context_answers"]
        if submissions:
            # 一次只接受一个提交，不能挑多个候选里恰好正确的那一个。
            if len(response.tool_calls) != 1:
                return {}, lookups, "ambiguous_submission"
            answers = submissions[0]["args"].get("answers")
            return (answers if isinstance(answers, dict) else {}), lookups, "submitted"
        if not response.tool_calls:
            # 结构化提交是公开协议；不利用标准答案猜测自然语言中的结果。
            return {}, lookups, "missing_submission"
        for call in response.tool_calls:
            try:
                if call["name"] not in tools_by_name:
                    value = {"error": "TOOL_UNAVAILABLE", "message": "本试验只支持历史回查和事实提交"}
                else:
                    value = await tools_by_name[call["name"]].ainvoke(call["args"])
            except Exception as error:
                value = {"error": type(error).__name__}
            lookups.append({"name": call["name"], "args": call["args"], "result": value})
            state["messages"].append(ToolMessage(name=call["name"], tool_call_id=call["id"],
                                                 content=json.dumps(value, ensure_ascii=False)))
    return {}, lookups, "step_limit"


def totals(calls):
    result = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cache_read_tokens": 0,
              "usage_missing_calls": 0, "summary_calls": 0, "model_calls": len(calls)}
    for call in calls:
        result["summary_calls"] += call["kind"] == "summary"
        usage = call.get("usage")
        if usage is None:
            result["usage_missing_calls"] += 1
            continue
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            result[key] += usage[key]
        result["cache_read_tokens"] += usage.get("input_token_details", {}).get("cache_read", 0)
    result["cache_detail_calls"] = sum("cache_read" in (c.get("usage") or {}).get("input_token_details", {}) for c in calls)
    return result


def load_cases():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    if sha(DATA / "cases.json") != manifest["cases_sha256"]:
        raise ValueError("冻结题目被修改")
    return manifest, json.loads((DATA / "cases.json").read_text(encoding="utf-8"))


def initial_state(case, execution):
    return {"messages": make_messages(case["turns"], execution.evidence, execution.owner, execution.session, case["id"]),
            "turn_clock": "2026-11-16 10:00", "turn_preferences": [],
            "active_skills": deepcopy(case["active_skills"]), "run_id": case["id"] + "-P1"}


def dry_run(config, cases, output):
    """调用前检验输入量级，确保没有偷偷降低生产阈值或让基线直接超限。"""
    rows = []
    for case in cases:
        execution = Execution(Store(output / f"{case['id']}.sqlite3"), "pilot", case["id"], config)
        tools = [*build_evidence_tools(execution.store, "pilot", case["id"]), submit_context_answers]
        state = initial_state(case, execution)
        state["messages"].append(HumanMessage(id="probe", content=case["probes"][0]["question"]))
        before = estimate_input(model_input(state, "main"), tools)
        apply_update(state, fold_only(state, tools, execution))
        after = estimate_input(model_input(state, "main"), tools)
        rows.append({"case": case["id"], "before_bytes": before, "folded_bytes": after,
                     "summary_expected": after >= config.input_token_limit * .75,
                     "within_input_limit": before <= config.input_token_limit})
    dump(output / "preflight.json", rows)
    print(json.dumps(rows, ensure_ascii=False))


async def run(output, preflight=False):
    manifest, cases = load_cases()
    config = replace(Config.load(), langfuse_public_key="", langfuse_secret_key="")
    assert config.input_token_limit == manifest["input_limit"], "配置变更需重新确定协议"
    output.mkdir(parents=True, exist_ok=False)
    if preflight:
        dry_run(config, cases, output)
        return
    protocol = {"manifest": manifest, "production_before": production_hashes(),
                "runner_sha256": sha(Path(__file__)), "model": config.bailian_model,
                "input_limit": config.input_token_limit, "token_budget_per_probe": config.token_budget,
                "tools": ["read_tool_evidence", "search_history", "submit_context_answers"],
                "scope": "离线固定历史/3检查点回放，非完整自主任务或生产流量评测",
                "strategy_order": "按case轮换执行顺序，减轻固定先后带来的缓存/服务波动影响",
                "answers_excluded_from_later_history": True}
    dump(output / "protocol.json", protocol)
    raw_model = ChatModel(config)
    rows, all_calls = [], []
    try:
        for case_number, case in enumerate(cases):
            order = STRATEGIES[case_number % 3:] + STRATEGIES[:case_number % 3]
            for strategy in order:
                folder = output / case["id"] / strategy
                folder.mkdir(parents=True)
                execution = Execution(Store(folder / "evidence.sqlite3"), "pilot", case["id"], config)
                tools = [*build_evidence_tools(execution.store, "pilot", case["id"]), submit_context_answers]
                model = RecordedModel(raw_model, folder)
                state = initial_state(case, execution)
                compact = build_compactor(model, tools, execution)
                row = {"case": case["id"], "strategy": strategy, "probes": []}
                for probe in case["probes"]:
                    state["messages"].extend(make_messages(probe["append_turns"], execution.evidence, "pilot", case["id"], probe["id"]))
                    state["run_id"] = case["id"] + "-" + probe["id"]
                    question_id = "question-" + probe["id"]
                    state["messages"].append(HumanMessage(id=question_id, content=probe["question"]))
                    model.context = {"case": case["id"], "strategy": strategy, "probe": probe["id"]}
                    started = time.monotonic()
                    result = {"probe": probe["id"], "before_bytes": estimate_input(model_input(state, "main"), tools)}
                    before_calls = len(model.calls)
                    try:
                        if strategy == "fold":
                            apply_update(state, fold_only(state, tools, execution))
                        elif strategy == "layered":
                            for _ in range(10):
                                update = await compact(state)
                                apply_update(state, update)
                                if not update.get("compact_again"):
                                    break
                            else:
                                raise RuntimeError("compaction_did_not_converge")
                        result["after_bytes"] = estimate_input(model_input(state, "main"), tools)
                        dump(folder / f"state-{probe['id']}.json", {**{k: v for k, v in state.items() if k != "messages"},
                                                                  "messages": messages_to_dict(state["messages"])})
                        # 检查回答及取证临时消息不写回；下一检查点只加冻结轨迹，避免答案泄漏。
                        actual, lookups, status = await answer_probe(model, deepcopy(state), tools, execution)
                        result.update(actual=actual, lookups=lookups, status=status)
                    except Exception as error:
                        result.update(actual={}, lookups=[], status="error", error_type=type(error).__name__,
                                      error_code=getattr(error, "code", None))
                    result["scores"] = score(probe["expected"], result["actual"])
                    result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                    result["usage"] = totals(model.calls[before_calls:])
                    row["probes"].append(result)
                    state["messages"] = [m for m in state["messages"] if m.id != question_id]
                    dump(folder / "result.json", row)
                    print(f"{case['id']} {strategy} {probe['id']}: {sum(result['scores'].values())}/5 {result['status']} input={result['usage']['input_tokens']} summary={result['usage']['summary_calls']}", flush=True)
                row["usage"] = totals(model.calls)
                dump(folder / "result.json", row)
                rows.append(row)
                all_calls.extend({**call, "case": case["id"], "strategy": strategy} for call in model.calls)
                dump(output / "partial.json", rows)
    finally:
        await raw_model.close()
    summary = {}
    for strategy in STRATEGIES:
        probes = [p for row in rows if row["strategy"] == strategy for p in row["probes"]]
        correct = sum(sum(p["scores"].values()) for p in probes)
        summary[strategy] = {**totals([c for c in all_calls if c["strategy"] == strategy]),
                             "correct_facts": correct, "total_facts": len(probes) * 5,
                             "fact_accuracy": correct / (len(probes) * 5),
                             "completed_probes": sum(p["status"] == "submitted" for p in probes),
                             "total_probes": len(probes), "evidence_calls": sum(len(p["lookups"]) for p in probes),
                             "elapsed_ms": round(sum(p["elapsed_ms"] for p in probes), 2)}
    after = production_hashes()
    report = {"summary": summary, "rows": rows, "production_unchanged": after == protocol["production_before"],
              "cases_unchanged": sha(DATA / "cases.json") == manifest["cases_sha256"]}
    dump(output / "report.json", report)
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.output, args.preflight))
