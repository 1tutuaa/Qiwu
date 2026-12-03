"""防止评测器把空答案、重复样本或越界商品计成漂亮成绩。"""
import json
import math
from types import SimpleNamespace

import pytest

from app.commerce.config import Config
from scripts.eval_product_retrieval import AblationProductSearch, aggregate, score


def product(sku, price=100):
    return {"skuId": sku, "productId": sku, "title": "牛奶", "description": "",
            "specification": "", "category": "食品", "productType": "牛奶",
            "priceCents": price, "active": True}


def case(gold, **overrides):
    return {"gold": gold, "filters": {}, "category": "ALL", "family": "name",
            "split": "test", **overrides}


def test_ranking_uses_all_relevant_skus_and_actual_positions():
    # 相关集合有十个 SKU，命中两个的 Recall 是 0.2，不能按 top-k 或返回数伪造。
    result = score(case([str(i) for i in range(10)]),
                   [product("noise"), product("0"), product("1")])
    assert result["recall_at_5"] == .2
    ideal = sum(1 / math.log2(i + 2) for i in range(5))
    assert result["ndcg_at_5"] == pytest.approx((1 / math.log2(3) + .5) / ideal)
    assert result["mrr_at_5"] == .5
    with pytest.raises(ValueError):
        score(case(["0"]), [product("0"), product("0")])


def test_empty_answer_is_not_perfect_recall_and_errors_do_not_pass():
    empty = case([], split="control", family="out_of_catalog")
    result = score(empty, [])
    assert result["recall_at_5"] is None
    assert result["ndcg_at_5"] is None
    assert result["control_pass"]
    assert not score(empty, [], error="TIMEOUT")["control_pass"]
    assert not score(empty, [product("unrelated")])["control_pass"]
    exact = case([], split="control", family="exact_sku", expected_error="PRODUCT_UNAVAILABLE")
    assert score(exact, [], error="PRODUCT_UNAVAILABLE")["control_pass"]


def test_constraints_check_all_returned_cards_and_repeats_do_not_add_cases():
    constrained = case(["ok"], filters={"maxPriceCents": 200})
    result = score(constrained, [product("ok")] + [product(str(i)) for i in range(4)] + [product("bad", 300)])
    assert result["constraint_violations"] == ["bad"]
    summary = aggregate([{"scores": result, "elapsed_ms": [10, 20, 30], "ranking_stable": True}])
    assert summary["cases"] == 1
    assert summary["constraint_violating_queries"] == 1
    assert summary["latency_p50_ms"] == 20


@pytest.mark.asyncio
async def test_ablation_keeps_production_qualification_and_exact_bypass(tmp_path):
    corpus = tmp_path / "products.json"
    corpus.write_text(json.dumps([product("SKU-A"), product("SKU-B", 1000), product("SKU-C")]), encoding="utf-8")
    search = AblationProductSearch(Config(product_catalog=corpus, data_dir=tmp_path))
    calls = []

    async def vector_search(query, category, version, *, query_filter, limit):
        conditions = query_filter.model_dump(exclude_none=True)
        calls.append(conditions)
        assert next(c for c in conditions["must"] if c["key"] == "priceCents")["range"]["lte"] == 200
        assert "passage_id" not in str(conditions)
        assert limit == 32
        return [SimpleNamespace(score=.8, payload={"passage_id": "SKU-C"}),
                SimpleNamespace(score=.3, payload={"passage_id": "SKU-A"})]

    search.vector.mode = "hybrid"
    search.vector.local = object()
    search.vector.search = vector_search
    for mode in ("bm25", "vector", "hybrid"):
        search.evaluation_mode = mode
        result = await search.search("牛奶", "食品", {"maxPriceCents": 200})
        assert all(p["priceCents"] <= 200 for p in result["products"])
        if mode == "vector":
            assert [p["skuId"] for p in result["products"]] == ["SKU-C"]
        before = len(calls)
        exact = await search.search("SKU-B", "食品", {"maxPriceCents": 200})
        assert exact["products"] == []
        assert len(calls) == before
    assert len(calls) == 2 and calls[0] == calls[1]
    search.vector.mode = "keyword_fallback"
    search.evaluation_mode = "hybrid"
    with pytest.raises(RuntimeError, match="意外降级"):
        await search.search("牛奶", "食品", {})
