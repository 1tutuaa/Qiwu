from types import SimpleNamespace

import pytest

from scripts.eval_natural_retrieval import choose_weight, score, style_top5


def test_style_dedup_keeps_first_merchant_and_fills_five_styles():
    documents = [SimpleNamespace(row={"productId": pid, "skuId": str(i)})
                 for i, pid in enumerate(["A", "A", "B", "C", "D", "E", "F"])]
    result = style_top5(documents)
    assert [p["productId"] for p in result] == list("ABCDE")
    assert result[0]["skuId"] == "0"


def test_missing_results_count_against_precision_but_not_ideal_dcg():
    assert score([{"productId": "A"}], ["A"]) == {
        "ndcg_at_5": 1., "precision_at_5": .2, "hit_at_5": 1}
    assert score([], ["A"])["ndcg_at_5"] == 0


def test_selection_prefers_equal_weights_on_tie_and_rejects_test_rows():
    rows = [{"split": "dev", "mode": f"hybrid_{weight:g}",
             "scores": {"ndcg_at_5": .5, "precision_at_5": .2, "hit_at_5": 1}}
            for weight in (.5, 1., 2.)]
    assert choose_weight(rows, [.5, 1., 2.])[0] == 1.
    rows[0]["split"] = "test"
    with pytest.raises(AssertionError):
        choose_weight(rows, [.5, 1., 2.])
