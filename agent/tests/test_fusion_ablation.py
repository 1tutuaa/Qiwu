from types import SimpleNamespace

import pytest

from app.infrastructure.retrieval.bm25 import reciprocal_rank_fusion
from scripts.eval_fusion_ablation import stable_order, style_fusion


def doc(sku, style):
    return SimpleNamespace(product_id=sku, row={"productId": style})


def test_ties_are_order_independent_but_close_scores_are_not_rounded():
    a, b, c = doc("A", "P1"), doc("B", "P2"), doc("C", "P3")
    rows = [(1., b), (1., a), (1.0000001, c)]
    assert [d.product_id for _, d in stable_order(rows)] == ["C", "A", "B"]
    assert stable_order(rows) == stable_order(rows[::-1])


def test_style_fusion_counts_once_per_branch_and_compacts_ranks():
    a, b, c = doc("A", "P1"), doc("B", "P1"), doc("C", "P2")
    scores = {d.row["productId"]: s for s, d in style_fusion([(3,a),(2,b),(1,c)],[(2,b),(1,c)])}
    assert scores["P1"] == pytest.approx(2.5/61)
    assert scores["P2"] == pytest.approx(2.5/62)


def test_unique_styles_match_existing_rrf_scores():
    a, b = doc("A", "P1"), doc("B", "P2")
    lexical, semantic = [(3,a),(2,b)], [(4,b),(1,a)]
    for k in (5, 10, 20, 60):
        assert style_fusion(lexical, semantic, k) == reciprocal_rank_fusion(lexical, semantic, k=k, weights=(1.,1.5))
