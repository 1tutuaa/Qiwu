"""商品检索消融：同一商品目录、过滤和 top-k，只切换召回路径。

本脚本不调用聊天模型或 Java，不修改生产搜索实现。混合组直接调用生产
ProductSearch._recall；另两组去掉其中一路。所有报告目录只能新建。
"""
import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import shutil
import sqlite3
import statistics
import tempfile
import time
import uuid

from app.commerce.catalog.filters import matches_constraints
from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.infrastructure.retrieval.bm25 import bm25_rank

ROOT = Path(__file__).resolve().parents[1]
MODES = ("bm25", "vector", "hybrid")


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def source_fingerprints():
    paths = [ROOT / "scripts/eval_product_retrieval.py"]
    paths += list((ROOT / "app/commerce/catalog").glob("*.py"))
    paths += list((ROOT / "app/commerce/rag").glob("*.py"))
    paths += list((ROOT / "app/infrastructure/retrieval").glob("*.py"))
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(paths)}


def copy_product_index(source, destination):
    """读取已提交的索引快照，避免锁住或更新日常服务的数据目录。"""
    source = source / "qdrant_products"
    for path in source.rglob("*"):
        if not path.is_file() or path.name in {".lock", "storage.sqlite-wal", "storage.sqlite-shm"}:
            continue
        target = destination / "qdrant_products" / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.name == "storage.sqlite":
            original = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            backup = sqlite3.connect(target)
            try:
                original.backup(backup)
            finally:
                backup.close()
                original.close()
        else:
            shutil.copyfile(path, target)


class AblationProductSearch(ProductSearch):
    """沿用生产入口的精确查询、类型推断、资格过滤和分页。"""
    evaluation_mode = "hybrid"

    async def _recall(self, query, eligible, ranking_query, conditions):
        if self.evaluation_mode == "hybrid":
            result = await super()._recall(query, eligible, ranking_query, conditions)
            if result[1] != "hybrid_rrf":
                raise RuntimeError(f"混合组意外降级：{result[2]}")
            return result
        if self.evaluation_mode == "bm25":
            return [doc for _, doc in bm25_rank(query, eligible)[:32]], "bm25", None
        # 与生产商品向量分支使用完全相同的候选集合、32 条限额和 0.45 门槛。
        by_id = {doc.product_id: doc for doc in eligible}
        async with asyncio.timeout(8):
            hits = await self.vector.search(ranking_query, "ALL", "catalog-v1",
                                            query_filter=conditions.to_qdrant(), limit=32)
        semantic = [by_id[hit.payload["passage_id"]] for hit in hits
                    if hit.payload["passage_id"] in by_id and hit.score >= .45]
        return semantic, "vector", None


def score(case, products, error=None, k=5):
    """只有有答案题计算排名指标；空答案不能混入召回率分母。"""
    returned = [p["skuId"] for p in products[:k]]
    if len(returned) != len(set(returned)):
        raise ValueError("检索重复返回同一个 SKU，不能重复计分")
    gold = set(case["gold"])
    hits = sum(sku in gold for sku in returned)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(gold))))
    dcg = sum(1 / math.log2(i + 2) for i, sku in enumerate(returned) if sku in gold)
    violations = [p["skuId"] for p in products
                  if not matches_constraints(p, case["filters"])
                  or case["category"] not in ("ALL", p["category"])]
    error_ok = error == case.get("expected_error")
    return {
        "hit_at_5": int(hits > 0) if gold else None,
        "recall_at_5": hits / len(gold) if gold else None,
        "ndcg_at_5": dcg / ideal if ideal else None,
        "mrr_at_5": next((1 / (i + 1) for i, sku in enumerate(returned) if sku in gold), 0) if gold else None,
        "constraint_violations": violations,
        "control_pass": (error_ok and not violations and
                         (set(returned) == gold if case["family"] == "exact_sku" else not returned))
                        if case["split"] == "control" else None,
        "unexpected_error": not error_ok,
    }


def percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def aggregate(rows):
    """一题只记一次质量分；重复执行只用来观察稳定性和耗时。"""
    result = {"cases": len(rows)}
    for metric in ("hit_at_5", "recall_at_5", "ndcg_at_5", "mrr_at_5"):
        values = [r["scores"][metric] for r in rows if r["scores"][metric] is not None]
        result[metric] = statistics.mean(values) if values else None
    timings = [value for row in rows for value in row["elapsed_ms"]]
    result.update(latency_p50_ms=percentile(timings, .5), latency_p95_ms=percentile(timings, .95),
                  constraint_violating_queries=sum(bool(r["scores"]["constraint_violations"]) for r in rows),
                  unexpected_errors=sum(r["scores"]["unexpected_error"] for r in rows),
                  unstable_queries=sum(not r["ranking_stable"] for r in rows))
    controls = [r["scores"]["control_pass"] for r in rows if r["scores"]["control_pass"] is not None]
    result["control_pass_rate"] = statistics.mean(controls) if controls else None
    return result


def comparison(rows, split):
    """按意图组重采样，避免把同一商品的三种说法当成独立证据。"""
    selected = [r for r in rows if r["split"] == split and r["scores"]["ndcg_at_5"] is not None]
    by_case = defaultdict(dict)
    for row in selected:
        by_case[row["id"]][row["mode"]] = row
    groups = defaultdict(list)
    for modes in by_case.values():
        groups[modes["hybrid"]["group"]].append(
            modes["hybrid"]["scores"]["ndcg_at_5"] - modes["bm25"]["scores"]["ndcg_at_5"])
    group_values = list(groups.values())
    rng = random.Random(20261116)
    samples = []
    for _ in range(2000):
        sampled = [value for _ in group_values for value in rng.choice(group_values)]
        samples.append(statistics.mean(sampled))
    baseline = statistics.mean(r["scores"]["ndcg_at_5"] for r in selected if r["mode"] == "bm25")
    delta = statistics.mean(value for values in group_values for value in values)
    return {"metric": "ndcg_at_5", "case_count": len(by_case), "intent_groups": len(groups),
            "hybrid_minus_bm25": delta, "relative_change": delta / baseline if baseline else None,
            "paired_group_bootstrap_95_percent_interval": [percentile(samples, .025), percentile(samples, .975)],
            "note": "区间仅描述这份助手标注样本的组间变动，不能代表线上分布"}


def summary_markdown(report):
    lines = ["# 商品检索消融结果", "",
             "真实本地 BGE-small-zh-v1.5 + Qdrant；无聊天模型、无 Java、无规则库评测。",
             "标签由编码助手基于冻结目录编写，尚未独立人工复核。没有为本轮成绩调参。",
             "同题比较 BM25、纯向量、生产混合检索；精确 SKU 与空答案不计入排名总分。", "",
             "| 分组 | 模式 | 题数 | Hit@5 | Recall@5 | nDCG@5 | MRR@5 | P50 / P95 ms |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for split in ("test", "dev"):
        for mode in MODES:
            m = report["aggregates"][split][mode]
            lines.append(f'| {split} | {mode} | {m["cases"]} | {m["hit_at_5"]:.2%} | {m["recall_at_5"]:.2%} | '
                         f'{m["ndcg_at_5"]:.4f} | {m["mrr_at_5"]:.4f} | '
                         f'{m["latency_p50_ms"]:.1f} / {m["latency_p95_ms"]:.1f} |')
    lines += ["", "## 验证分组按题型", "",
              "| 题型 | 模式 | 题数 | Recall@5 | nDCG@5 | Hit@5 |",
              "|---|---|---:|---:|---:|---:|"]
    for family, modes in report["test_families"].items():
        for mode, m in modes.items():
            lines.append(f'| {family} | {mode} | {m["cases"]} | {m["recall_at_5"]:.2%} | '
                         f'{m["ndcg_at_5"]:.4f} | {m["hit_at_5"]:.2%} |')
    diff = report["comparisons"]["test"]
    low, high = diff["paired_group_bootstrap_95_percent_interval"]
    lines += ["", f'验证分组混合相对 BM25 的 nDCG@5 差值：{diff["hybrid_minus_bm25"]:+.4f}；'
              f'相对变化 {diff["relative_change"]:+.2%}。意图组重采样 95% 区间 [{low:+.4f}, {high:+.4f}]。',
              "", "## 控制题", "", "| 类型 | 模式 | 题数 | 通过率 |", "|---|---|---:|---:|"]
    for family, modes in report["controls"].items():
        for mode, m in modes.items():
            lines.append(f'| {family} | {mode} | {m["cases"]} | {m["control_pass_rate"]:.2%} |')
    lines += ["", "## 口径和限制", "",
              "- 精确规格题的相关答案是同品牌、同完整标题的所有商户 SKU；用途题按列出的完整商品类型标注。",
              "- Recall@5 = 前五命中的相关 SKU 数 / 全部相关 SKU 数。相关 SKU 超过五个时无法达到 100%，因此以 nDCG@5 为主，并单列用途题。",
              "- nDCG 使用二值相关标签，按理想前五排序归一化；Hit@5 只看是否至少找到一个相关 SKU。",
              "- 名称、改写、价格题按商品分组划分 dev/test。test 表示预先保留的验证分组，不是独立真人问题或线上流量。",
              "- 无答案控制通过表示返回空列表或预期业务错误；返回无关近邻不等于最终模型一定会编造答案。",
              "- 硬过滤包括类别、价格及显式属性；品牌和包装文字未实现硬过滤，其错误体现在相关性排名里。",
              "- 时延包含查询向量生成、资格过滤和搜索，排除初始化建库；单进程预热后轮换三种模式，三次重复不当成三份质量样本。",
              "- 生产未配置 reranker；混合组是 BM25 + 向量的等权 RRF，候选各 32，RRF k=60，向量阈值 0.45。",
              "- 不代表端到端 Agent 成功率、真实库存正确率或线上负载下的吞吐量。",
              "", "## 验证题的排名差异（全部保留）", "",
              "| 题号 | 查询 | BM25 nDCG | 混合 nDCG | 差值 |", "|---|---|---:|---:|---:|"]
    for row in report["deltas"]:
        lines.append(f'| {row["id"]} | {row["query"]} | {row["bm25"]:.4f} | '
                     f'{row["hybrid"]:.4f} | {row["delta"]:+.4f} |')
    return "\n".join(lines) + "\n"


async def run(args):
    fixture, output = args.fixture.resolve(), args.output.resolve()
    manifest_path = fixture / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    corpus = ROOT / manifest["corpus"]
    if digest(corpus) != manifest["corpus_sha256"] or digest(fixture / "cases.json") != manifest["cases_sha256"]:
        raise ValueError("冻结商品或题目指纹不匹配")
    cases = json.loads((fixture / "cases.json").read_text(encoding="utf-8"))
    if args.repetitions < 1:
        raise ValueError("重复次数至少为一")
    output.mkdir(parents=True, exist_ok=False)
    sources = source_fingerprints()
    production = Config.load()
    encoder = production.local_embedding_dir or production.data_dir / "models/bge-small-zh-v1.5"
    metadata = {"started_at": datetime.now(timezone.utc).isoformat(), "manifest_sha256": digest(manifest_path),
                "manifest": manifest, "sources": sources, "repetitions": args.repetitions,
                "embedding_files": {p: digest(encoder / p) for p in ("model_quantized.onnx", "tokenizer.json")},
                "timing": "warm single-process, shuffled cases and rotated mode order; initialization excluded"}
    write_json(output / "metadata.json", metadata)
    measurements = defaultdict(list)
    with tempfile.TemporaryDirectory(prefix="qiwu-product-retrieval-") as temporary:
        directory = Path(temporary)
        copy_product_index(production.data_dir, directory)
        # 明确禁用外部嵌入和精排，配置对象不保存任何密钥。
        config = Config(product_catalog=corpus, data_dir=directory, local_embedding_dir=encoder,
                        qdrant_url=production.qdrant_url, qdrant_api_key=production.qdrant_api_key,
                        qdrant_prefix="eval_" + uuid.uuid4().hex[:12] if production.qdrant_url else "shop")
        search = AblationProductSearch(config)
        started = time.perf_counter()
        await search.start()
        try:
            if search.vector.mode != "hybrid" or search.vector.local is None:
                raise RuntimeError(f"本地向量未就绪：{search.vector.degraded_reason}")
            metadata.update(initialization_seconds=time.perf_counter() - started,
                            qdrant_backend="server" if config.qdrant_url else "local",
                            embedding_source=search.vector.embedding_source, collection=search.vector.collection,
                            active_documents=len(search.documents))
            write_json(output / "metadata.json", metadata)
            # 预热词项缓存和查询编码器，避免第一个 BM25 请求承担全部分词成本。
            bm25_rank("预热", search.documents)
            warmup = next(c for c in cases if c["split"] == "dev")
            for mode in MODES:
                search.evaluation_mode = mode
                await search.search(warmup["query"], warmup["category"], warmup["filters"])
            rng = random.Random(20261116)
            with (output / "measurements.jsonl").open("w", encoding="utf-8") as stream:
                for repetition in range(1, args.repetitions + 1):
                    shuffled = list(cases)
                    rng.shuffle(shuffled)
                    for number, case in enumerate(shuffled):
                        offset = (number + repetition) % len(MODES)
                        for mode in MODES[offset:] + MODES[:offset]:
                            search.evaluation_mode = mode
                            start = time.perf_counter()
                            result, error = {}, None
                            try:
                                result = await search.search(case["query"], case["category"], case["filters"])
                            except BusinessError as failure:
                                error = failure.code
                            elapsed = (time.perf_counter() - start) * 1000
                            products = result.get("products", [])
                            scores = score(case, products, error)
                            measurement = {"id": case["id"], "mode": mode, "repetition": repetition,
                                           "elapsed_ms": elapsed, "error": error,
                                           "retrieval_mode": result.get("retrieval_mode"),
                                           "total_candidates": result.get("total_candidates"),
                                           "returned": products, "scores": scores}
                            measurements[(case["id"], mode)].append(measurement)
                            stream.write(json.dumps(measurement, ensure_ascii=False) + "\n")
                            stream.flush()
                        if (number + 1) % 20 == 0:
                            print(f"重复 {repetition}/{args.repetitions}：完成 {number + 1}/{len(cases)} 题", flush=True)
        finally:
            await search.close()
    rows = []
    for case in cases:
        for mode in MODES:
            runs = measurements[(case["id"], mode)]
            signatures = {(json.dumps([p["skuId"] for p in r["returned"]]), r["error"]) for r in runs}
            rows.append({**case, "mode": mode, "scores": runs[0]["scores"],
                         "returned": runs[0]["returned"], "elapsed_ms": [r["elapsed_ms"] for r in runs],
                         "ranking_stable": len(signatures) == 1})
    report = {"metadata": metadata, "rows": rows,
              "sources_stable": sources == source_fingerprints(),
              "data_stable": digest(corpus) == manifest["corpus_sha256"]
                             and digest(fixture / "cases.json") == manifest["cases_sha256"],
              "aggregates": {split: {mode: aggregate([r for r in rows if r["split"] == split and r["mode"] == mode])
                                    for mode in MODES} for split in ("dev", "test")},
              "test_families": {family: {mode: aggregate([r for r in rows if r["split"] == "test"
                                                          and r["family"] == family and r["mode"] == mode])
                                         for mode in MODES}
                               for family in ("name", "paraphrase", "price_filter", "purpose")},
              "controls": {family: {mode: aggregate([r for r in rows if r["family"] == family and r["mode"] == mode])
                                    for mode in MODES}
                           for family in ("exact_sku", "out_of_catalog", "empty_filter")},
              "comparisons": {split: comparison(rows, split) for split in ("dev", "test")}}
    by_id = defaultdict(dict)
    for row in rows:
        if row["split"] == "test":
            by_id[row["id"]][row["mode"]] = row
    report["deltas"] = sorted([
        {"id": identifier, "query": modes["hybrid"]["query"],
         "bm25": modes["bm25"]["scores"]["ndcg_at_5"], "hybrid": modes["hybrid"]["scores"]["ndcg_at_5"],
         "delta": modes["hybrid"]["scores"]["ndcg_at_5"] - modes["bm25"]["scores"]["ndcg_at_5"]}
        for identifier, modes in by_id.items()], key=lambda row: (row["delta"], row["id"]))
    write_json(output / "report.json", report)
    (output / "结果.md").write_text(summary_markdown(report), encoding="utf-8")
    print(json.dumps({"test": report["aggregates"]["test"], "comparison": report["comparisons"]["test"],
                      "report": str(output / "结果.md")}, ensure_ascii=False), flush=True)
    if not report["sources_stable"] or not report["data_stable"]:
        raise RuntimeError("执行期间源码或数据变化，本次结果不能作为可复现验收")
    if any(r["scores"]["unexpected_error"] or not r["ranking_stable"] for r in rows):
        raise RuntimeError("存在异常或排名不稳定，请查看原始测量记录")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, default=ROOT / "eval/product-retrieval/v1")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    asyncio.run(run(parser.parse_args()))
