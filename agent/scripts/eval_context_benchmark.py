"""三策略、三次重复的正式固定历史回放；直接输入与全部调用成本分开统计。"""
import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from langchain_core.messages import HumanMessage, messages_to_dict
from langchain_core.utils.function_calling import convert_to_openai_tool
from scripts.eval_context_pilot import (
    dump, sha, production_hashes, STRATEGIES, initial_state, make_messages, fold_only,
    apply_update, answer_probe, score, totals, submit_context_answers,
)
from app.commerce.config import Config
from app.commerce.context.compaction import build_compactor
from app.commerce.governance.execution import Execution
from app.commerce.governance.budget import estimate_input
from app.commerce.context.model_input import model_input
from app.commerce.models.chat import ChatModel, usage_metadata
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools

DATA = ROOT / "eval/context-compression/benchmark-v1"


def load_frozen():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    assert sha(DATA / "cases.json") == manifest["cases_sha256"], "题目指纹不符"
    cases = json.loads((DATA / "cases.json").read_text(encoding="utf-8"))
    assert len(cases) == manifest["case_count"] == 12
    return manifest, cases


class AccountedChatModel(ChatModel):
    """补充观测层：即使响应已收到但解析失败，也保留供应商 usage；不改变模型请求。"""
    last_response = None

    async def _create(self, **request):
        self.last_response = None
        result, provider = await super()._create(**request)
        self.last_response = {"usage": usage_metadata(result.usage), "model": result.model,
                              "provider": provider, "finish_reason": result.choices[0].finish_reason}
        return result, provider


class RecordedModel:
    def __init__(self, model, folder):
        self.model, self.folder, self.calls, self.context = model, folder, [], {}

    async def invoke(self, kind, messages, tools=()):
        record = {**self.context, "kind": kind, "status": "started", "messages": messages_to_dict(messages),
                  "tool_schemas": [convert_to_openai_tool(t) for t in tools],
                  "input_estimate_bytes": estimate_input(messages, tools)}
        self.calls.append(record)
        path = self.folder / f"call-{len(self.calls):03d}.json"
        dump(path, record)
        started = time.monotonic()
        self.model.last_response = None
        try:
            response = await (self.model.summarize(messages) if kind == "summary" else self.model.reply(messages, tools))
            record.update(status="ok", response=messages_to_dict([response])[0], usage=response.usage_metadata)
            return response
        except Exception as error:
            record.update(status="error", error_type=type(error).__name__, error_code=getattr(error, "code", None))
            raise
        finally:
            if self.model.last_response:
                record["provider_response"] = self.model.last_response
                record["usage"] = self.model.last_response["usage"]
            record["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            dump(path, record)

    async def summarize(self, messages):
        return await self.invoke("summary", messages)

    async def reply(self, messages, tools):
        return await self.invoke("answer", messages, tools)


def probe_cost(calls):
    """第一次正式回答的输入表示直接压缩；后续回查及摘要另外计入净成本。"""
    answers = [c for c in calls if c["kind"] == "answer"]
    first = (answers[0].get("usage") if answers else None) or {}
    return {"first_answer_input_tokens": first.get("input_tokens"),
            "summary_input_tokens": sum((c.get("usage") or {}).get("input_tokens", 0) for c in calls if c["kind"] == "summary"),
            "followup_input_tokens": sum((c.get("usage") or {}).get("input_tokens", 0) for c in answers[1:]),
            "usage": totals(calls)}


def audit_ledger(folder, row):
    with sqlite3.connect(folder / "evidence.sqlite3") as db:
        count, inputs, outputs, estimated = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(input_tokens),0),COALESCE(SUM(output_tokens),0),COALESCE(SUM(estimated),0) FROM model_usage"
        ).fetchone()
    return {"calls": count, "input_tokens": inputs, "output_tokens": outputs, "estimated_calls": estimated,
            "matches_usage": (count, inputs, outputs, estimated) == (
                row["usage"]["model_calls"], row["usage"]["input_tokens"], row["usage"]["output_tokens"], 0)}


async def run(output):
    manifest, cases = load_frozen()
    config = replace(Config.load(), langfuse_public_key="", langfuse_secret_key="")
    assert config.chat_configured, "未配置模型"
    assert config.input_token_limit == manifest["input_limit"]
    output.mkdir(parents=True, exist_ok=False)
    production = production_hashes()
    # 运行前锁定协议、代码和题目；不中途根据分数改配置或重跑某一失败题取最好成绩。
    snapshot = output / "source-snapshot"
    snapshot.mkdir()
    sources = [Path(__file__), ROOT / "scripts/eval_context_pilot.py", ROOT / "scripts/freeze_context_benchmark.py"]
    for path in sources:
        shutil.copy2(path, snapshot / path.name)
    protocol = {"manifest": manifest, "production_before": production,
                "source_hashes": {p.name: sha(p) for p in sources}, "model": config.bailian_model,
                "input_limit": config.input_token_limit, "budget_per_probe": config.token_budget,
                "strategy_order": "(case_index + repeat_index) % 3 轮换", "repeats": 3,
                "temperature": "生产默认；不显式覆盖", "scope": "固定历史离线回放，非全业务图或线上流量",
                "first_answer_metric": "每检查点首次回答请求的实际input_tokens，不含摘要和回查",
                "net_metric": "同一检查点所有模型调用input/total tokens，含摘要及回查",
                "failed_probes": "计入预定事实分母；已发生用量不剔除；另报两侧均完成的配对结果",
                "trace_source": "预制历史成本不计；检查答案不进入后续历史；没有额外LLM裁判"}
    dump(output / "protocol.json", protocol)
    raw_model = AccountedChatModel(config)
    rows = []
    try:
        for repeat in range(3):
            for case_index, case in enumerate(cases):
                offset = (case_index + repeat) % 3
                for strategy in STRATEGIES[offset:] + STRATEGIES[:offset]:
                    folder = output / f"repeat-{repeat+1}" / case["id"] / strategy
                    folder.mkdir(parents=True)
                    execution = Execution(Store(folder / "evidence.sqlite3"), "pilot", case["id"], config)
                    tools = [*build_evidence_tools(execution.store, "pilot", case["id"]), submit_context_answers]
                    model = RecordedModel(raw_model, folder)
                    state = initial_state(case, execution)
                    compact = build_compactor(model, tools, execution)
                    row = {"case": case["id"], "title": case["title"], "profile": case["profile"],
                           "cohort": case["cohort"], "repeat": repeat + 1, "strategy": strategy, "probes": []}
                    for probe in case["probes"]:
                        state["messages"].extend(make_messages(probe["append_turns"], execution.evidence,
                                                               "pilot", case["id"], probe["id"]))
                        state["run_id"] = case["id"] + "-" + probe["id"]
                        question_id = "question-" + probe["id"]
                        state["messages"].append(HumanMessage(id=question_id, content=probe["question"]))
                        model.context = {"case": case["id"], "strategy": strategy, "repeat": repeat + 1, "probe": probe["id"]}
                        before_calls, started = len(model.calls), time.monotonic()
                        result = {"probe": probe["id"], "before_bytes": estimate_input(model_input(state, "main"), tools)}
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
                            dump(folder / f"state-{probe['id']}.json", {**{k:v for k,v in state.items() if k != "messages"},
                                                                      "messages": messages_to_dict(state["messages"])})
                            actual, lookups, status = await answer_probe(model, deepcopy(state), tools, execution)
                            result.update(actual=actual, lookups=lookups, status=status)
                        except Exception as error:
                            result.update(actual={}, lookups=[], status="error", error_type=type(error).__name__,
                                          error_code=getattr(error, "code", None))
                        result["scores"] = score(probe["expected"], result["actual"])
                        result.update(probe_cost(model.calls[before_calls:]))
                        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                        row["probes"].append(result)
                        state["messages"] = [m for m in state["messages"] if m.id != question_id]
                        dump(folder / "result.json", row)
                    row["usage"] = totals(model.calls)
                    row["ledger"] = audit_ledger(folder, row)
                    dump(folder / "result.json", row)
                    rows.append(row)
                    dump(output / "partial.json", rows)
                    correct = sum(sum(p["scores"].values()) for p in row["probes"])
                    print(f"R{repeat+1} {case['id']} {strategy}: {correct}/15 input={row['usage']['input_tokens']} summaries={row['usage']['summary_calls']}", flush=True)
    finally:
        await raw_model.close()
    dump(output / "report.json", {"rows": rows, "production_unchanged": production == production_hashes(),
                                  "cases_unchanged": sha(DATA / "cases.json") == manifest["cases_sha256"],
                                  "expected_rows": 108, "completed_rows": len(rows)})
    print(f"Finished {len(rows)} rows; raw report: {output / 'report.json'}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(run(parser.parse_args().output))
