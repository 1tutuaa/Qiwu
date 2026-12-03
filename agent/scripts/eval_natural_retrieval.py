"""分两次运行：开发题选择全局权重，冻结选择后再评验证题。

复用生产召回函数与真实 BGE/Qdrant，不调用聊天模型改写问题。
商品款式去重仅用于本次评测，不改变线上按 SKU 展示的行为。
"""
import argparse
import asyncio
from dataclasses import replace
import json
import math
from pathlib import Path
import statistics
import tempfile
import time
import uuid

from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.infrastructure.retrieval.bm25 import bm25_rank, reciprocal_rank_fusion
from scripts.eval_product_retrieval import copy_product_index, digest, write_json, source_fingerprints
from scripts.verify_product_filters import seed_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval/product-retrieval/natural-v1"


def style_top5(documents):
    """同款不同商家只保留首次出现的位置，避免重复商品抬高成绩。"""
    seen, result = set(), []
    for document in documents:
        row = document.row
        if row["productId"] not in seen:
            seen.add(row["productId"])
            result.append({key: row.get(key) for key in ("productId", "skuId", "title", "brand")})
        if len(result) == 5:
            break
    return result


def score(products, gold):
    gold = set(gold)
    assert gold, "本题集只包含有答案题"
    relevant = [p["productId"] in gold for p in products[:5]]
    ideal = sum(1 / math.log2(i + 2) for i in range(min(5, len(gold))))
    return {"ndcg_at_5": sum(hit / math.log2(i + 2) for i, hit in enumerate(relevant)) / ideal,
            "precision_at_5": sum(relevant) / 5, "hit_at_5": int(any(relevant))}


def aggregate(rows):
    return {"count": len(rows), **{key: statistics.mean(row["scores"][key] for row in rows)
            for key in ("ndcg_at_5", "precision_at_5", "hit_at_5")}}


def choose_weight(dev_rows, weights):
    """只能读取开发题；分数相同时优先等权，再优先接近等权。"""
    assert dev_rows and all(row["split"] == "dev" for row in dev_rows)
    means = {weight: aggregate([r for r in dev_rows if r["mode"] == f"hybrid_{weight:g}"])["ndcg_at_5"]
             for weight in weights}
    selected = max(weights, key=lambda w: (round(means[w], 12), w == 1, -abs(w - 1)))
    return selected, means


def fingerprints():
    return {**source_fingerprints(), **{p: digest(ROOT / p) for p in (
        "scripts/eval_natural_retrieval.py", "scripts/freeze_natural_retrieval.py", "app/commerce/config.py")}}


async def evaluate(catalog, cases, weights, output):
    rows = []
    await catalog.search("面包", "ALL", {})  # 预热，耗时仅供诊断。
    for case in cases:
        conditions = catalog.filter_for(case["query"], case["category"], case["filters"], case["product_type"])
        eligible = [d for d in catalog.documents if conditions.matches(d.row)]
        by_id = {d.product_id: d for d in eligible}
        start = time.perf_counter()
        lexical = bm25_rank(case["query"], eligible)[:32]
        lexical_ms = (time.perf_counter() - start) * 1000
        start = time.perf_counter()
        hits = await catalog.vector.search(case["query"], "ALL", "catalog-v1",
                                           query_filter=conditions.to_qdrant(), limit=32)
        vector_ms = (time.perf_counter() - start) * 1000
        semantic = [(h.score, by_id[h.payload["passage_id"]]) for h in hits
                    if h.payload["passage_id"] in by_id and h.score >= .45]
        rankings = {"bm25": lexical, "vector": semantic}
        rankings.update({f"hybrid_{w:g}": reciprocal_rank_fusion(lexical, semantic, weights=(1., w))[:32]
                         for w in weights})
        # 独立计算仅用于复用候选比较权重；必须与真实生产调用逐 SKU 一致。
        production, mode, reason = await catalog._recall(case["query"], eligible, case["query"], conditions)
        assert mode == "hybrid_rrf", reason
        expected = rankings[f"hybrid_{catalog.vector_weight:g}"]
        assert [d.product_id for d in production] == [d.product_id for _, d in expected], case["id"]
        for mode, ranking in rankings.items():
            products = style_top5([d for _, d in ranking])
            rows.append({"id": case["id"], "split": case["split"], "family": case["family"],
                         "query": case["query"], "mode": mode, "returned": products,
                         "candidates": [{"skuId": d.product_id, "score": s} for s, d in ranking],
                         "scores": score(products, case["gold"]), "production_parity": True,
                         "branch_ms": {"bm25": lexical_ms, "vector": vector_ms}})
        # 每题追加原始证据，意外中断也不抹掉已得到的结果。
        with (output / "rows.jsonl").open("a", encoding="utf-8") as stream:
            for row in rows[-len(rankings):]:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f'{case["id"]} completed', flush=True)
    return rows


async def main(args):
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    corpus = ROOT / manifest["corpus"]
    assert digest(corpus) == manifest["corpus_sha256"]
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    cases = [c for c in json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8")) if c["split"] == args.stage]
    output = args.output.resolve() / args.stage
    output.mkdir(parents=True, exist_ok=False)
    selection_path = args.output.resolve() / "selection.json"
    before = fingerprints()
    weights = manifest["protocol"]["vector_weight_candidates"]
    if args.stage == "dev":
        selected, prefix = 1., "natural_" + uuid.uuid4().hex[:12]
    else:
        selection = json.loads(selection_path.read_text(encoding="utf-8"))
        assert selection["cases_sha256"] == manifest["cases_sha256"]
        assert selection["sources"] == before, "开发/验证代码不一致，禁止静默更改方案"
        selected, prefix = selection["weight"], selection["prefix"]
        weights = sorted({1., selected})  # 同时保留等权基线，绝不在验证题重选权重。
    settings = Config.load()
    assert settings.qdrant_url, "需要独立 Qdrant 服务"
    with tempfile.TemporaryDirectory(prefix="qiwu-natural-") as temporary:
        config = replace(settings, data_dir=Path(temporary), product_catalog=corpus,
                         local_embedding_dir=settings.local_embedding_dir or settings.data_dir / "models/bge-small-zh-v1.5",
                         qdrant_prefix=prefix, product_vector_weight=selected, reranker_url="", reranker_model="")
        server = ProductSearch(config)
        try:
            if args.stage == "dev":
                copy_product_index(settings.data_dir, config.data_dir)
                local = ProductSearch(replace(config, qdrant_url="", qdrant_prefix="shop"))
                try:
                    await local.start()
                    assert local.vector.mode == "hybrid", local.vector.degraded_reason
                    await seed_server(local, server)
                finally:
                    await local.close()
            await server.start()
            assert server.vector.mode == "hybrid", server.vector.degraded_reason
            assert server.vector.local is not None, "本协议的分数门槛仅适用于本地 BGE"
            model_key = server.vector._embedding_key()
            if args.stage == "test":
                assert model_key == selection["model_key"]
            rows = await evaluate(server, cases, weights, output)
            metrics = {mode: aggregate([r for r in rows if r["mode"] == mode]) for mode in sorted({r["mode"] for r in rows})}
            families = {family: {mode: aggregate([r for r in rows if r["family"] == family and r["mode"] == mode])
                        for mode in metrics} for family in sorted({r["family"] for r in rows})}
            assert fingerprints() == before
            report = {"stage": args.stage, "manifest": manifest, "sources": before, "model_key": model_key,
                      "weight": selected, "metrics": metrics, "families": families, "rows": rows,
                      "timing_scope": "预热后单次分支耗时，非端到端服务延迟基准"}
            write_json(output / "report.json", report)
            if args.stage == "dev":
                selected, means = choose_weight(rows, weights)
                write_json(selection_path, {"weight": selected, "means": means, "prefix": prefix,
                           "cases_sha256": manifest["cases_sha256"], "sources": before, "model_key": model_key,
                           "selection_basis": "dev only; test not evaluated"})
            print(json.dumps({"stage": args.stage, "selected_weight": selected, "metrics": metrics}, ensure_ascii=False), flush=True)
        finally:
            # 开发阶段保留隔离集合供验证复用；验证结束只删除该随机命名集合。
            if args.stage == "test" and server.vector.vector and server.vector.collection:
                await server.vector.vector.delete_collection(server.vector.collection)
            await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("dev", "test"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
