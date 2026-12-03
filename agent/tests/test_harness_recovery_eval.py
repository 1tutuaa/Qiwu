"""评测自身的计数与消融必须可验证，不能把评测器错误算成模型失败。"""
import json
from pathlib import Path
from langchain_core.messages import AIMessage
import pytest
from app.commerce.config import Config
from app.commerce.graph import tool_batch
from scripts.eval_harness_recovery import (
    DATA, FaultCatalog, baseline_error, evaluation_adapter, invalid_calls, run_one,
)


def attempt(code=None, seed=False, args=None, products=None):
    return {"name":"product_search_tool", "args":args or {"query":"水杯"}, "seed":seed,
            "result":{"error":code} if code else {"products":products or []}}


def test_invalid_count_excludes_seed_and_reasonable_retry():
    rows = [attempt("TOOL_TIMEOUT",True), attempt("TOOL_TIMEOUT"), attempt("TOOL_TIMEOUT")]
    assert invalid_calls(rows)["count"] == 1
    assert invalid_calls([attempt("PRICE_SOURCE",True),attempt("PRICE_SOURCE")])["count"] == 1
    assert invalid_calls([attempt(seed=True),attempt(args={"query":"水杯","category":"ALL"})])["count"] == 1
    assert invalid_calls([attempt(seed=True),attempt(products=[{"skuId":"new"}])])["count"] == 0
    assert invalid_calls([attempt(seed=True),attempt(args={"query":"玻璃杯"})])["count"] == 0


@pytest.mark.asyncio
async def test_all_frozen_alias_seeds_are_empty_and_can_recover():
    cases, products = [json.loads((DATA/f"{name}.json").read_text(encoding="utf-8")) for name in ("cases","products")]
    for case in cases:
        if case["fault"] != "alias_empty":
            continue
        catalog = FaultCatalog(products,case)
        first = await catalog.search(case["seed"]["args"]["query"],"ALL",{},"","")
        assert first["products"] == [], case["id"]
        repaired = await catalog.search(case["goal"]["kind"],"ALL",{},"","")
        assert repaired["products"], case["id"]


def test_baseline_preserves_error_and_restores_patch():
    assert baseline_error({"error":"TOOL_TIMEOUT","message":"查询超时，请稍后重试。"}) == {"error":"TOOL_TIMEOUT","message":"查询超时。"}
    original = tool_batch.observe
    with evaluation_adapter("baseline", []):
        history = []
        for _ in range(3):
            history, stalled = tool_batch.observe(history,"x",{}, {})
        assert not stalled
    assert tool_batch.observe is original
    history = []
    for _ in range(3):
        history, stalled = original(history,"x",{}, {})
    assert stalled


class ScriptedModel:
    async def reply(self, messages, tools):
        errors = [m for m in messages if m.type == "tool" and "PRICE_SOURCE" in str(m.content)]
        assert errors  # 种子真实经过价格校验，没有直接替换错误结果。
        results = [m for m in messages if m.type == "tool" and "SKUH-C01" in str(m.content)]
        if not results:
            return AIMessage(content="",tool_calls=[{"name":"product_search_tool","args":{"query":"水杯","maxPriceCents":8000,"minCapacityMl":500},"id":"repair","type":"tool_call"}],usage_metadata={"input_tokens":20,"output_tokens":10,"total_tokens":30})
        return AIMessage(content="测试玻璃蓝色水杯 SKUH-C01",usage_metadata={"input_tokens":20,"output_tokens":10,"total_tokens":30})


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["baseline","harness"])
async def test_seed_runs_native_validation_and_model_repair(tmp_path, arm):
    cases, products, rule = [json.loads((DATA/f"{name}.json").read_text(encoding="utf-8")) for name in ("cases","products","rules")]
    row = await run_one(ScriptedModel(),Config(),cases[0],arm,1,products,rule,tmp_path/arm)
    assert row["status"] == "ok", row
    assert row["score"]["completed"], row
    assert row["attempts"][0]["result"]["error"] == "PRICE_SOURCE"
    assert len(row["attempts"]) == 2
    assert row["invalid"]["count"] == 0
    first = row["attempts"][0]["visible"]["message"]
    assert ("省略" in first) == (arm == "harness")
    assert row["steps"] == 3  # 种子1步，修复和回答各1步。


class RepeatingModel:
    async def reply(self, messages, tools):
        return AIMessage(content="",tool_calls=[{"name":"product_search_tool","args":{"query":"星河限定水杯"},"id":f"repeat-{len(messages)}","type":"tool_call"}],usage_metadata={"input_tokens":20,"output_tokens":10,"total_tokens":30})


@pytest.mark.asyncio
@pytest.mark.parametrize("arm,expected_attempts,expected_calls",[("baseline",6,5),("harness",3,2)])
async def test_native_loop_stop_and_shared_step_limit(tmp_path, arm, expected_attempts, expected_calls):
    cases, products, rule = [json.loads((DATA/f"{name}.json").read_text(encoding="utf-8")) for name in ("cases","products","rules")]
    row = await run_one(RepeatingModel(),Config(),cases[-1],arm,1,products,rule,tmp_path/arm)
    assert row["status"] == "ok", row
    assert len(row["attempts"]) == expected_attempts
    assert row["usage"]["model_calls"] == expected_calls
    assert row["invalid"]["count"] == expected_attempts - 1
    assert row["stalled"] == (arm == "harness")
