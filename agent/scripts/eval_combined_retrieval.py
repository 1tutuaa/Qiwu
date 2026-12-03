"""合并已见题目形成64题回归集，冻结后重新召回；不把历史分数相加冒充重跑。"""
import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import tempfile
import uuid

from app.commerce.catalog.documents import load_documents
from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from scripts.eval_bm25_threshold import production_hashes
from scripts.eval_exact_retrieval import summarize
from scripts.eval_natural_retrieval import evaluate
from scripts.eval_product_retrieval import copy_product_index, digest, write_json
from scripts.verify_product_filters import seed_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval/product-retrieval/combined-v1"
CORPUS = ROOT / "eval/agent-scenarios/v1/products.json"
MODES = ("bm25", "vector", "hybrid_1.5")


def freeze():
    assert not FIXTURE.exists(), "不覆盖已经冻结的回归集"
    cases, sources = [], {}
    for version in ("natural-v1", "exact-v1"):
        directory = FIXTURE.parent / version
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert digest(directory / "cases.json") == manifest["cases_sha256"]
        assert digest(CORPUS) == manifest["corpus_sha256"]
        sources[version] = {"cases_sha256": digest(directory / "cases.json"),
                            "manifest_sha256": digest(directory / "manifest.json")}
        for original in json.loads((directory / "cases.json").read_text(encoding="utf-8")):
            # 标签、查询、筛选条件和原split全部照搬，只补可追溯的来源。
            cases.append({**original, "id": version + ":" + original["id"],
                          "source": version, "original_id": original["id"],
                          "used_for_tuning": version == "natural-v1" and original["split"] == "dev"})
    assert len(cases) == 64 and len({c["id"] for c in cases}) == 64
    assert len({c["query"] for c in cases}) == 64, "有完全重复问题，应先明确去重口径"
    random.Random(20261116).shuffle(cases)
    FIXTURE.mkdir(parents=True)
    write_json(FIXTURE / "cases.json", cases)
    write_json(FIXTURE / "manifest.json", {
        "created_at": datetime.now(timezone.utc).isoformat(), "count": 64, "shuffle_seed": 20261116,
        "corpus_sha256": digest(CORPUS), "cases_sha256": digest(FIXTURE / "cases.json"),
        "sources": sources, "production_sources": production_hashes(), "script_sha256": digest(Path(__file__)),
        "helpers": {name: digest(ROOT / name) for name in (
            "scripts/eval_natural_retrieval.py", "scripts/eval_exact_retrieval.py",
            "scripts/eval_product_retrieval.py", "scripts/verify_product_filters.py")},
        "families": dict(Counter(c["family"] for c in cases)), "tuning_queries": 10,
        "scope": "已见题目合并的64题回归对照；包含调参题，不能作为独立验证或线上分布",
        "protocol": {"modes": MODES, "weights": [1, 1.5], "rrf_k": 60, "bm25_min_score": 0,
                     "vector_min_score": .45, "branch_limit": 32, "fused_limit": 32,
                     "unit": "productId dedup then top5", "primary": "ndcg_at_5",
                     "secondary": ["hit_at_1", "hit_at_5", "recall_at_5"],
                     "tuning": "none", "report": "all64, without10tuning, source, family; equal weight per query"}})
    products = {d.row["productId"]: d.row for d in load_documents(CORPUS)}
    lines = ["# 64题商品检索回归集", "", "自然语言40题+精确区分24题，原题和原答案不改；固定随机顺序。",
             "包含原10道开发题；其它题也已查看过结果，因此整个集合按回归诊断使用，不是新独立验证集。", ""]
    for c in cases:
        lines += [f'## {c["id"]} · {c["family"]} · 原分组 {c["split"]}', "", c["query"], "",
                  f'曾用于调参：{"是" if c["used_for_tuning"] else "否"}', "", "相关款式："]
        lines += [f'- {pid}：{products[pid]["brand"]} {products[pid]["title"]}' for pid in c["gold"]]
        lines += [""]
    (FIXTURE / "题目与答案.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"frozen": len(cases), "families": dict(Counter(c["family"] for c in cases)),
                      "cases_sha256": digest(FIXTURE / "cases.json")}, ensure_ascii=False))


def table(metrics):
    lines = ["| 方式 | nDCG@5 | 首条命中率 | 前五命中率 | Recall@5 |", "|---|---:|---:|---:|---:|"]
    for mode, m in metrics.items():
        lines.append(f'| {mode} | {m["ndcg_at_5"]:.4f} | {m["hit_at_1"]:.2%} | {m["hit_at_5"]:.2%} | {m["recall_at_5"]:.2%} |')
    return lines


async def run(output):
    output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    assert digest(CORPUS) == manifest["corpus_sha256"]
    assert digest(Path(__file__)) == manifest["script_sha256"]
    assert all(digest(ROOT / path) == value for path, value in manifest["helpers"].items())
    before = production_hashes()
    assert before == manifest["production_sources"]
    cases = json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8"))
    write_json(output / "protocol.json", manifest)
    settings = Config.load()
    assert settings.qdrant_url, "需要独立Qdrant服务"
    with tempfile.TemporaryDirectory(prefix="qiwu-combined-") as temporary:
        config = replace(settings, data_dir=Path(temporary), product_catalog=CORPUS,
                         local_embedding_dir=settings.local_embedding_dir or settings.data_dir / "models/bge-small-zh-v1.5",
                         qdrant_prefix="combined_" + uuid.uuid4().hex[:12], product_vector_weight=1.5,
                         reranker_url="", reranker_model="")
        copy_product_index(settings.data_dir, config.data_dir)
        local = ProductSearch(replace(config, qdrant_url="", qdrant_prefix="shop"))
        server = ProductSearch(config)
        try:
            await local.start()
            assert local.vector.mode == "hybrid", local.vector.degraded_reason
            await seed_server(local, server)
            await server.start()
            assert server.vector.mode == "hybrid" and server.vector.local is not None
            rows = await evaluate(server, cases, [1.5], output)
            by_id = {c["id"]: c for c in cases}
            for row in rows:
                c = by_id[row["id"]]
                ids = [p["productId"] for p in row["returned"]]
                row.update(source=c["source"], original_id=c["original_id"], used_for_tuning=c["used_for_tuning"],
                           hit_at_1=int(bool(ids) and ids[0] in c["gold"]),
                           recall_at_5=len(set(ids) & set(c["gold"])) / len(c["gold"]))
            def metrics(subset):
                return {m: summarize([r for r in subset if r["mode"] == m]) for m in MODES}
            total = metrics(rows)
            non_tuning = metrics([r for r in rows if not r["used_for_tuning"]])
            families = {f: metrics([r for r in rows if r["family"] == f]) for f in manifest["families"]}
            sources = {s: metrics([r for r in rows if r["source"] == s]) for s in manifest["sources"]}
            assert len(rows) == 64 * 3 and all(r["production_parity"] for r in rows)
            assert production_hashes() == before
            assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
            report = {"manifest": manifest, "metrics": total, "without_tuning": non_tuning,
                      "families": families, "sources": sources, "rows": rows,
                      "production_unchanged": True, "model_key": server.vector._embedding_key(),
                      "completed_at": datetime.now(timezone.utc).isoformat()}
            write_json(output / "report.json", report)
            lines = ["# 64题统一重跑结果", "", "真实重新召回，不是历史分数加权汇总。所有题等权，不改标签、不删除失败、不调参数。",
                     "混合权重1:1.5，BM25未加新阈值，规则库和聊天模型不在范围内。", "",
                     "## 全部64题（含10道曾参与调参的开发题）", "", *table(total), "",
                     "## 排除原开发题的54题（仍为已见回归题，不是新独立测试）", "", *table(non_tuning), "",
                     "## 分组nDCG@5", "", "| 题型 | 数量 | BM25 | 向量 | 混合 |", "|---|---:|---:|---:|---:|"]
            for f, ms in families.items():
                lines.append(f'| {f} | {manifest["families"][f]} | ' + ' | '.join(f'{ms[m]["ndcg_at_5"]:.4f}' for m in MODES) + ' |')
            lines += ["", "## 逐题结果", "", "| 题号 | 原分组 | BM25 nDCG | 向量 nDCG | 混合 nDCG |", "|---|---|---:|---:|---:|"]
            for c in cases:
                ms = {r["mode"]: r["scores"]["ndcg_at_5"] for r in rows if r["id"] == c["id"]}
                lines.append(f'| {c["id"]} | {c["split"]} | ' + ' | '.join(f'{ms[m]:.4f}' for m in MODES) + ' |')
            lines += ["", "## 使用边界", "", "题型比原组丰富，但不覆盖所有情况：没有空答案、错别字、多轮指代等专项；不是线上请求抽样。",
                      "题目及标签由助手按目录构造，尚未独立人工复核；部分题共享商品或相似产品族，不能视为64个独立样本。",
                      "全部题的历史成绩都已查看，10道还参与过权重与阈值探索。全64与去除10题的结果均只能作描述性回归对照。",
                      "题型配比影响总分。新总分不能与旧40或24题直接相减作为算法优化收益，也不能据此断言混合必优或统计显著。",
                      "保留全部失败与原始候选；生产源码、语料和题集指纹核对通过。"]
            (output / "结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(json.dumps({"metrics": total, "without_tuning": non_tuning, "families": families}, ensure_ascii=False), flush=True)
        finally:
            if server.vector.vector:
                name = f"{config.qdrant_prefix}_products_{server.vector._embedding_key()}"
                if await server.vector.vector.collection_exists(name):
                    await server.vector.vector.delete_collection(name)
            await server.close()
            await local.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("freeze", "run"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.stage == "freeze":
        freeze()
    else:
        if args.output is None:
            parser.error("run requires --output")
        asyncio.run(run(args.output.resolve()))
