"""开发集单因素实验：稳定同分、款式融合、RRF k；仅回放冻结候选。"""
import argparse
from collections import defaultdict
from itertools import groupby
import json
from pathlib import Path
import random

from app.commerce.catalog.documents import load_documents
from app.infrastructure.retrieval.bm25 import reciprocal_rank_fusion
from scripts.eval_bm25_threshold import production_hashes
from scripts.eval_natural_retrieval import aggregate, score, style_top5
from scripts.eval_product_retrieval import digest, write_json

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval/product-retrieval/natural-v1"
SOURCE = ROOT / "eval/verification/natural-retrieval-20261116/run-v1/dev/report.json"
# 每组只动一个因素，不把稳定排序、款式融合和不同k叠加。
VARIANTS = (("baseline", 60), ("stable_ties", 60), ("style_fusion", 60),
            ("k_5", 5), ("k_10", 10), ("k_20", 20))


def stable_order(ranking):
    """只处理完全同分，不四舍五入把不同分数强行当成相同。"""
    return sorted(ranking, key=lambda pair: (-pair[0], pair[1].product_id))


def style_fusion(lexical, semantic, k=60):
    """每路先按款式保留首次出现，再使用去重后的连续名次贡献一次分数。

    这里不扩召回池，仍然只处理原来的32个SKU。展示代表SKU固定选候选中的
    最小编号，仅用于可追溯回放；不表示线上商户选择或价格排序方案。
    """
    totals, representatives = {}, {}
    for ranking, weight in ((lexical, 1.), (semantic, 1.5)):
        seen, rank = set(), 0
        for _, doc in ranking:
            pid = doc.row["productId"]
            previous = representatives.get(pid)
            if previous is None or doc.product_id < previous.product_id:
                representatives[pid] = doc
            if pid in seen:
                continue
            seen.add(pid)
            rank += 1
            totals[pid] = totals.get(pid, 0.) + weight / (k + rank)
    return [(totals[pid], representatives[pid]) for pid in sorted(totals, key=lambda p: (-totals[p], p))][:32]


def fuse(variant, lexical, semantic, k):
    if variant == "stable_ties":
        lexical, semantic = stable_order(lexical), stable_order(semantic)
    if variant == "style_fusion":
        return style_fusion(lexical, semantic, k)
    return reciprocal_rank_fusion(lexical, semantic, k=k, weights=(1., 1.5))[:32]


def permute_ties(ranking, rng):
    """保持分数顺序与候选集合，只模拟同分SKU任意排列。"""
    shuffled = []
    for _, items in groupby(ranking, key=lambda pair: pair[0]):
        items = list(items)
        rng.shuffle(items)
        shuffled.extend(items)
    return shuffled


def main(output):
    output.mkdir(parents=True, exist_ok=False)
    before = production_hashes()
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    corpus = ROOT / manifest["corpus"]
    assert digest(corpus) == manifest["corpus_sha256"]
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    assert source["stage"] == "dev" and source["manifest"] == manifest
    cases = {c["id"]: c for c in json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8")) if c["split"] == "dev"}
    assert len(cases) == 10
    grouped = defaultdict(dict)
    for row in source["rows"]:
        assert row["split"] == "dev" and row["id"] in cases
        grouped[row["id"]][row["mode"]] = row
    assert set(cases) == set(grouped)
    docs = {d.product_id: d for d in load_documents(corpus)}
    protocol = {"variants": VARIANTS, "weights": [1, 1.5], "bm25_threshold": 0,
                "source_sha256": digest(SOURCE), "manifest_sha256": digest(FIXTURE / "manifest.json"),
                "script_sha256": digest(Path(__file__)), "production_before": before,
                "scope": "10 development queries, offline replay; no test results read",
                "single_factor": "each variant compared independently with original SKU RRF k60",
                "candidate_pool": "same recorded top32 per branch; no additional retrieval",
                "tie_stress": "20 fixed seeds, permute exactly equal scores inside recorded candidate pool only",
                "limitations": "does not test equal-score candidates crossing retrieval cutoff; style grouping does not refill pool"}
    write_json(output / "protocol.json", protocol)
    rows, stability = [], []
    for identifier, case in cases.items():
        recorded = grouped[identifier]
        lexical = [(p["score"], docs[p["skuId"]]) for p in recorded["bm25"]["candidates"]]
        semantic = [(p["score"], docs[p["skuId"]]) for p in recorded["vector"]["candidates"]]
        assert lexical == stable_order(lexical), "生产BM25已按分数和SKU排序"
        for variant, k in VARIANTS:
            ranking = fuse(variant, lexical, semantic, k)
            products = style_top5([d for _, d in ranking])
            scores = score(products, case["gold"])
            if variant == "baseline":
                assert [d.product_id for _, d in ranking] == [p["skuId"] for p in recorded["hybrid_1.5"]["candidates"]]
                assert scores == recorded["hybrid_1.5"]["scores"]
            rows.append({"id": identifier, "query": case["query"], "family": case["family"],
                         "variant": variant, "k": k, "scores": scores, "returned": products,
                         "ranking": [{"skuId": d.product_id, "productId": d.row["productId"], "score": s} for s, d in ranking],
                         "delta_ndcg": scores["ndcg_at_5"] - recorded["hybrid_1.5"]["scores"]["ndcg_at_5"],
                         "candidate_styles": {"bm25": len({d.row["productId"] for _, d in lexical}),
                                              "vector": len({d.row["productId"] for _, d in semantic})}})
        # 与相关性成绩分开记录：稳定性目标是同一输入集合产生一致排序。
        for variant in ("baseline", "stable_ties"):
            sequences, scores, trials = set(), [], []
            for seed in range(20):
                rng = random.Random(20261116 + seed)
                ranking = fuse(variant, permute_ties(lexical, rng), permute_ties(semantic, rng), 60)
                products = style_top5([d for _, d in ranking])
                ids = tuple(p["productId"] for p in products)
                ndcg = score(products, case["gold"])["ndcg_at_5"]
                sequences.add(ids)
                scores.append(ndcg)
                trials.append({"seed": 20261116 + seed, "top5": ids, "ndcg": ndcg})
            if variant == "stable_ties":
                assert len(sequences) == 1
            stability.append({"id": identifier, "variant": variant, "unique_top5": len(sequences),
                              "min_ndcg": min(scores), "max_ndcg": max(scores), "trials": trials})
    metrics = {}
    for variant, _ in VARIANTS:
        selected = [r for r in rows if r["variant"] == variant]
        metrics[variant] = {**aggregate(selected),
                            "improved": sum(r["delta_ndcg"] > 1e-9 for r in selected),
                            "worsened": sum(r["delta_ndcg"] < -1e-9 for r in selected)}
    stable_metrics = {v: {"queries_with_changed_order": sum(r["unique_top5"] > 1 for r in stability if r["variant"] == v)}
                      for v in ("baseline", "stable_ties")}
    assert production_hashes() == before
    assert digest(SOURCE) == protocol["source_sha256"]
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    write_json(output / "report.json", {"protocol": protocol, "metrics": metrics, "rows": rows,
               "stability": stability, "stability_summary": stable_metrics, "production_unchanged": True,
               "references": {m: aggregate([r for r in source["rows"] if r["mode"] == m]) for m in ("bm25", "vector")}})
    lines = ["# 融合单因素开发集实验", "", "仅10道开发题；固定原始候选、1:1.5权重与分数门槛。未改生产、未评验证题。",
             "各组独立与原始SKU融合k60比较，没有把多个改动同时叠加。", "",
             "| 方案 | nDCG@5 | Precision@5 | Hit@5 | 改善题数 | 下降题数 |",
             "|---|---:|---:|---:|---:|---:|"]
    for v, m in metrics.items():
        lines.append(f'| {v} | {m["ndcg_at_5"]:.4f} | {m["precision_at_5"]:.1%} | {m["hit_at_5"]:.1%} | {m["improved"]} | {m["worsened"]} |')
    lines += ["", "## 同分扰动检查", "", "对每题固定候选分别打乱完全同分的顺序20次（两路均扰动），观察前五款顺序。"]
    for v, m in stable_metrics.items():
        lines.append(f'- {v}：{m["queries_with_changed_order"]}/10题出现不同前五款顺序。')
    lines += ["", "## 逐题nDCG", "", "| 题号 | 原方案 | 稳定同分 | 款式融合 | k5 | k10 | k20 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for identifier in cases:
        values = {r["variant"]: r["scores"]["ndcg_at_5"] for r in rows if r["id"] == identifier}
        lines.append(f'| {identifier} | ' + ' | '.join(f'{values[v]:.4f}' for v, _ in VARIANTS) + ' |')
    lines += ["", "## 实验边界", "", "稳定同分只在已返回的32条候选内按(-分数, SKU)排序，未验证召回边界外的同分候选集合稳定性。",
              "款式融合按每路首次出现去重、连续重新编号；每款每路贡献一次，不扩容补足32款；代表SKU只用于追踪，不决定线上商户。",
              "k组保留原始SKU顺序和融合粒度，未叠加稳定同分或款式融合，因此效果不能直接相加。",
              "开发集仅10题，已用于权重和阈值探索，标签未独立人工复核；本次只用于判断下一步方向，不宣称泛化收益。",
              "原方案逐SKU及指标完全复现；生产源码、原报告和冻结题目保持不变。"]
    (output / "结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"metrics": metrics, "stability": stable_metrics}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output.resolve())
