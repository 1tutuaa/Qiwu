"""只在已冻结的开发集回放 BM25 阈值，不访问验证结果或修改生产配置。

阈值按分数单调过滤，所以从原先按分数排序的 top32 中过滤，等价于先对
完整排序过滤再截取 top32。不重新请求向量服务，避免引入额外的候选波动。
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from app.commerce.catalog.documents import load_documents
from app.infrastructure.retrieval.bm25 import reciprocal_rank_fusion
from scripts.eval_natural_retrieval import aggregate, score, style_top5
from scripts.eval_product_retrieval import digest, write_json

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "eval/verification/natural-retrieval-20261116/run-v1/dev/report.json"
FIXTURE = ROOT / "eval/product-retrieval/natural-v1"
# 在查看本次阈值结果之前声明网格。只探索开发题，不据此宣称泛化收益。
THRESHOLDS = (0, 2, 5, 8, 10, 15, 20, 30, 50)
VECTOR_WEIGHT = 1.5


def production_hashes():
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted((ROOT / "app").rglob("*.py"))}


def main(output):
    output.mkdir(parents=True, exist_ok=False)
    before = production_hashes()
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    corpus = ROOT / manifest["corpus"]
    assert digest(corpus) == manifest["corpus_sha256"]
    cases = {c["id"]: c for c in json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8"))
             if c["split"] == "dev"}
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    assert source["stage"] == "dev" and len(cases) == 10
    assert source["manifest"] == manifest
    grouped = defaultdict(dict)
    for row in source["rows"]:
        assert row["split"] == "dev" and row["id"] in cases
        grouped[row["id"]][row["mode"]] = row
    assert set(grouped) == set(cases)
    documents = {d.product_id: d for d in load_documents(corpus)}
    protocol = {"scope": "10 development queries only; offline candidate replay",
                "thresholds": THRESHOLDS, "keep_rule": "BM25 score >= threshold; original scores > 0",
                "vector_weight": VECTOR_WEIGHT, "rrf_k": 60, "candidate_limit": 32,
                "selection": "highest dev mean nDCG@5, ties prefer lowest threshold",
                "source_sha256": digest(SOURCE), "manifest_sha256": digest(FIXTURE / "manifest.json"),
                "script_sha256": digest(Path(__file__)), "production_before": before}
    write_json(output / "protocol.json", protocol)
    rows, metrics = [], []
    for threshold in THRESHOLDS:
        for identifier, case in cases.items():
            recorded = grouped[identifier]
            lexical = [(p["score"], documents[p["skuId"]]) for p in recorded["bm25"]["candidates"]]
            semantic = [(p["score"], documents[p["skuId"]]) for p in recorded["vector"]["candidates"]]
            assert all(a[0] >= b[0] for a, b in zip(lexical, lexical[1:]))
            kept = [(s, d) for s, d in lexical if s >= threshold]
            removed = [(s, d) for s, d in lexical if s < threshold]
            fused = reciprocal_rank_fusion(kept, semantic, weights=(1., VECTOR_WEIGHT))[:32]
            returned = style_top5([d for _, d in fused])
            scores = score(returned, case["gold"])
            if threshold == 0:
                assert [d.product_id for _, d in fused] == [p["skuId"] for p in recorded["hybrid_1.5"]["candidates"]]
                assert scores == recorded["hybrid_1.5"]["scores"]
            if not kept:
                assert returned == style_top5([d for _, d in semantic])
            gold = set(case["gold"])
            removed_good = [d.product_id for _, d in removed if d.row["productId"] in gold]
            rows.append({"id": identifier, "query": case["query"], "threshold": threshold,
                         "scores": scores, "returned": returned, "bm25_kept": len(kept),
                         "removed_relevant_skus": removed_good,
                         "removed_irrelevant_skus": [d.product_id for _, d in removed if d.row["productId"] not in gold],
                         "original_relevant_skus": sum(d.row["productId"] in gold for _, d in lexical),
                         "delta_ndcg": scores["ndcg_at_5"] - recorded["hybrid_1.5"]["scores"]["ndcg_at_5"]})
        current = [r for r in rows if r["threshold"] == threshold]
        metrics.append({"threshold": threshold, **aggregate(current),
                        "empty_bm25_queries": sum(r["bm25_kept"] == 0 for r in current),
                        "removed_relevant_skus": sum(len(r["removed_relevant_skus"]) for r in current),
                        "removed_irrelevant_skus": sum(len(r["removed_irrelevant_skus"]) for r in current),
                        "original_relevant_skus": sum(r["original_relevant_skus"] for r in current),
                        "improved_queries": sum(r["delta_ndcg"] > 1e-9 for r in current),
                        "worsened_queries": sum(r["delta_ndcg"] < -1e-9 for r in current)})
    best = max(metrics, key=lambda m: (m["ndcg_at_5"], -m["threshold"]))
    references = {mode: aggregate([r for r in source["rows"] if r["mode"] == mode])
                  for mode in ("bm25", "vector", "hybrid_1.5")}
    after = production_hashes()
    assert before == after, "生产源码发生变化"
    write_json(output / "report.json", {"protocol": protocol, "metrics": metrics, "rows": rows,
               "best_dev_threshold": best["threshold"], "references": references,
               "production_unchanged": True, "baseline_replay_exact": True})
    lines = ["# BM25 阈值：仅开发集离线回放", "",
             "10 道开发题，固定 BM25:向量权重为 1:1.5。只改变 BM25 候选门槛，未运行验证集、未修改生产代码。",
             "阈值 0 完整复现原始 SKU 排序和分数；空 BM25 分支与纯向量排序一致。", "",
             "| 阈值 | nDCG@5 | Precision@5 | Hit@5 | BM25为空题数 | 删去相关SKU | 删去无关SKU | 改善/下降题数 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for m in metrics:
        lines.append(f'| {m["threshold"]} | {m["ndcg_at_5"]:.4f} | {m["precision_at_5"]:.1%} | {m["hit_at_5"]:.1%} | {m["empty_bm25_queries"]}/10 | {m["removed_relevant_skus"]} | {m["removed_irrelevant_skus"]} | {m["improved_queries"]}/{m["worsened_queries"]} |')
    lines += ["", f'开发集最佳阈值：{best["threshold"]}；纯向量参照 nDCG@5={references["vector"]["ndcg_at_5"]:.4f}。',
              "删除数量按每题原始 top32 SKU 累计，含同款不同商家，相关性以冻结标签为准；不是独立商品数量。",
              "相关SKU被删不代表最终一定丢失：向量分支可能仍召回它。反过来，阈值只筛掉候选，不会补回召回池外的商品。",
              "开发题曾用于选择融合权重，本次继续调阈值，只能作为探索；数据仅10题、标签未独立人工复核，不作泛化或显著性结论。", "",
              "## 最佳阈值的逐题变化", ""]
    for row in rows:
        if row["threshold"] == best["threshold"]:
            lines.append(f'- {row["id"]}：{row["query"]}；nDCG={row["scores"]["ndcg_at_5"]:.4f}，相对无阈值 {row["delta_ndcg"]:+.4f}；BM25剩余 {row["bm25_kept"]} 条。')
    (output / "结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"metrics": metrics, "best_dev_threshold": best["threshold"], "references": references}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output.resolve())
