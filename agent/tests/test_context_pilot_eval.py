"""只检验评测口径，避免把评分器/状态应用错误当成压缩效果。"""
import json

import pytest
from langchain_core.messages import HumanMessage, RemoveMessage

from scripts.eval_context_pilot import (
    apply_update, fold_only, initial_state, load_cases, score, submit_context_answers, totals,
)
from app.commerce.config import Config
from app.commerce.context.compaction import build_compactor
from app.commerce.governance.execution import Execution
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools


def test_exact_grading_rejects_bool_number_and_missing_field():
    assert score({"quantity": 1, "authorized": False, "price": None},
                 {"quantity": True, "authorized": False}) == {
                     "quantity": False, "authorized": True, "price": False}


def test_usage_includes_summary_and_unknown_usage_is_not_silent_zero():
    calls = [{"kind": "answer", "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}},
             {"kind": "summary", "usage": {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100}},
             {"kind": "summary", "usage": None}]
    assert totals(calls)["total_tokens"] == 210
    assert totals(calls)["summary_calls"] == 2
    assert totals(calls)["usage_missing_calls"] == 1


def test_removal_uses_real_message_reducer():
    state = {"messages": [HumanMessage(id="old", content="旧"), HumanMessage(id="new", content="新")]}
    apply_update(state, {"messages": [RemoveMessage(id="old")], "history_summary": {"task": "旧"}})
    assert [m.id for m in state["messages"]] == ["new"]


@pytest.mark.asyncio
async def test_fold_ablation_matches_production_first_layer(tmp_path):
    _, cases = load_cases()
    execution = Execution(Store(tmp_path / "test.sqlite3"), "pilot", "C01", Config())
    tools = [*build_evidence_tools(execution.store, "pilot", "C01"), submit_context_answers]
    state = initial_state(cases[0], execution)
    state["messages"].append(HumanMessage(content=cases[0]["probes"][0]["question"]))

    class NoSummaryExpected:
        async def summarize(self, messages):
            raise AssertionError("本题第一层已经足够，不应调用摘要")

    first_layer = fold_only(state, tools, execution)
    real = await build_compactor(NoSummaryExpected(), tools, execution)(state)
    assert first_layer["archived_tools"] == real["archived_tools"]
    assert len(first_layer["archived_tools"]) == 3


def test_fixture_hash_and_expected_fact_count():
    manifest, cases = load_cases()
    assert manifest["case_count"] == len(cases) == 6
    assert sum(len(p["expected"]) for c in cases for p in c["probes"]) == 90
    # 三个检查点问题固定，标准答案不进入 seed history。
    for case in cases:
        assert "expected" not in json.dumps(case["turns"], ensure_ascii=False)
