"""正式评测的成本拆分与冻结题目检查。"""
from scripts.eval_context_benchmark import load_frozen, probe_cost
from scripts.summarize_context_benchmark import paired_metrics, reduction


def test_direct_cost_does_not_hide_summary_or_lookup_cost():
    def call(kind, tokens):
        return {"kind": kind, "usage": {"input_tokens": tokens, "output_tokens": 10, "total_tokens": tokens + 10}}
    cost = probe_cost([call("summary", 900), call("answer", 300), call("answer", 400)])
    assert cost["first_answer_input_tokens"] == 300
    assert cost["summary_input_tokens"] == 900
    assert cost["followup_input_tokens"] == 400
    assert cost["usage"]["input_tokens"] == 1600


def test_no_answer_is_missing_not_zero_direct_input():
    cost = probe_cost([{"kind": "summary", "usage": None}])
    assert cost["first_answer_input_tokens"] is None
    assert cost["usage"]["usage_missing_calls"] == 1


def test_frozen_case_counts_updates_and_controls():
    manifest, cases = load_frozen()
    assert manifest["repeats"] == 3
    assert len({c["id"] for c in cases}) == 12
    assert sum(len(p["expected"]) for c in cases for p in c["probes"]) == 180
    assert sum(c["cohort"] == "new_frozen" for c in cases) == 6
    assert any(c["profile"] == "short_control" for c in cases)
    short = next(c for c in cases if c["id"] == "C07")
    assert short["probes"][0]["expected"]["quantity"] == 2
    assert short["probes"][1]["expected"]["quantity"] == 3
    assert short["probes"][2]["expected"]["max_price"] == 95


def test_paired_metrics_separate_direct_and_net_costs():
    rows = [
        {"repeat": 1, "case": "A", "strategy": "none", "probes": [
            {"probe": "P1", "first_answer_input_tokens": 200, "status": "submitted", "usage": {"input_tokens": 200}}]},
        {"repeat": 1, "case": "A", "strategy": "fold", "probes": [
            {"probe": "P1", "first_answer_input_tokens": 100, "status": "submitted", "usage": {"input_tokens": 400}}]},
    ]
    result = paired_metrics(rows, "fold")
    assert result["first_answer"]["reduction"] == .5
    assert result["both_submitted_net"]["reduction"] == -1
    # 失败不能当成“输入为0”；两侧均完成的补充指标明确缩小分母。
    rows[1]["probes"][0].update(status="error", first_answer_input_tokens=None)
    result = paired_metrics(rows, "fold")
    assert result["first_answer"]["pairs"] == 0
    assert result["both_submitted_net"]["pairs"] == 0
    assert reduction(0, 0) is None
