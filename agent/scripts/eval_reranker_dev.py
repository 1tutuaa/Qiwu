"""真实精排对照：开发后锁定配置，再评原验证组；不修改生产配置。"""
import argparse
import asyncio
from dataclasses import replace
import json
import math
from pathlib import Path
import time
from urllib.parse import urlsplit

from app.commerce.catalog.documents import load_documents
from app.commerce.catalog.rerank import ProductReranker
from app.commerce.config import Config
from scripts.eval_bm25_threshold import production_hashes
from scripts.eval_natural_retrieval import aggregate, score, style_top5
from scripts.eval_product_retrieval import digest, write_json, percentile

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval/product-retrieval/natural-v1"
SOURCE = ROOT / "eval/verification/natural-retrieval-20261116/run-v1/dev/report.json"
API_DOC = "https://help.aliyun.com/zh/model-studio/text-rerank-api"


async def main(output, split="dev"):
    output.mkdir(parents=True, exist_ok=False)
    source_path = SOURCE if split == "dev" else SOURCE.parent.parent / "test/report.json"
    expected_count = 10 if split == "dev" else 30
    frozen_path = ROOT / "eval/verification/reranker-dev-20261116-qwen3/protocol.json"
    frozen = json.loads(frozen_path.read_text(encoding="utf-8")) if split == "test" else None
    settings = Config.load()
    if frozen is not None:
        # 验证组必须复用已选配置，不能因为环境变量变化静默换模型或端点。
        assert frozen["endpoint"] == "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
        assert frozen["model"] == "qwen3-rerank" and frozen["protocol"] == "dashscope"
        assert settings.bailian_key and urlsplit(settings.bailian_url).hostname == "dashscope.aliyuncs.com"
        config = replace(settings, reranker_url=frozen["endpoint"], reranker_model=frozen["model"],
                         reranker_protocol=frozen["protocol"], reranker_key=settings.bailian_key)
        credential_source = "existing_dashscope_key_in_memory_only"
    elif settings.reranker_url and settings.reranker_model:
        config = settings
        credential_source = "configured_reranker"
    else:
        # 只复用已配置的百炼官方站点凭据，不把密钥发送给任意第三方地址。
        assert settings.bailian_key and urlsplit(settings.bailian_url).hostname == "dashscope.aliyuncs.com", "需配置百炼或精排服务"
        config = replace(settings,
                         reranker_url="https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
                         reranker_model="qwen3-rerank", reranker_protocol="dashscope",
                         reranker_key=settings.bailian_key)
        credential_source = "existing_dashscope_key_in_memory_only"
    before = production_hashes()
    env_before = digest(ROOT / ".env") if (ROOT / ".env").exists() else None
    if frozen is not None:
        assert before == frozen["production_before"], "生产文本或适配器已变，不能混作固定配置对照"
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
    corpus = ROOT / manifest["corpus"]
    assert digest(corpus) == manifest["corpus_sha256"]
    cases = {c["id"]: c for c in json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8")) if c["split"] == split}
    source = json.loads(source_path.read_text(encoding="utf-8"))
    assert source["stage"] == split and source["manifest"] == manifest
    assert all(r["split"] == split and r["id"] in cases for r in source["rows"])
    baselines = {r["id"]: r for r in source["rows"] if r["mode"] == "hybrid_1.5"}
    assert set(baselines) == set(cases) and len(cases) == expected_count
    docs = {d.product_id: d for d in load_documents(corpus)}
    ranker = ProductReranker(config)
    protocol = {"scope": f"{expected_count} {split} queries; real model reranks fixed original hybrid top32 SKU",
                "split": split,
                "model": config.reranker_model, "endpoint": ranker.url, "protocol": config.reranker_protocol,
                "credential_source": credential_source, "credentials_saved": False, "api_docs": API_DOC,
                "timeout_seconds": 6, "retry": 0, "on_failure": "record failure and retain original order",
                "source_sha256": digest(source_path), "cases_sha256": manifest["cases_sha256"],
                "corpus_sha256": manifest["corpus_sha256"], "production_before": before,
                "script_sha256": digest(Path(__file__)), "text": "unchanged SkuDocument.searchable_text",
                "fusion": {"weights": [1, 1.5], "k": 60, "bm25_threshold": 0},
                "metrics": ["ndcg_at_5", "precision_at_5", "hit_at_5", "added_rerank_ms"],
                "other_changes": "none; no pool expansion, no grouping, no new text or query rewriting"}
    if frozen is not None:
        locked_fields = ("model", "endpoint", "protocol", "timeout_seconds", "retry", "on_failure", "text", "fusion",
                         "cases_sha256", "corpus_sha256", "other_changes")
        assert all(protocol[key] == frozen[key] for key in locked_fields)
        protocol.update(locked_fields=list(locked_fields), locked_config_matches_dev=True,
                        dev_protocol_sha256=digest(frozen_path))
    write_json(output / "protocol.json", protocol)
    active_evidence = {}

    async def record_response(response):
        """只记录允许公开的响应字段；不保存请求头、配置对象和错误原文。"""
        await response.aread()
        active_evidence["http_status"] = response.status_code
        if not response.is_success:
            return
        body = response.json()
        results = body.get("output", body).get("results", [])
        active_evidence.update(request_id=body.get("request_id", body.get("id")),
                               usage=body.get("usage", {}),
                               results=[{"index": r.get("index"), "relevance_score": r.get("relevance_score")} for r in results])

    ranker.client.event_hooks["response"].append(record_response)
    rows = []
    try:
        for identifier, case in cases.items():
            baseline = baselines[identifier]
            candidates = [docs[p["skuId"]] for p in baseline["candidates"]]
            assert len(candidates) <= 32
            assert score(style_top5(candidates), case["gold"]) == baseline["scores"]
            # 请求前保存实际输入，保证失败也有证据，但绝不包含密钥。
            write_json(output / f"{identifier}-input.json", {"query": case["query"], "documents": [
                {"skuId": d.product_id, "productId": d.row["productId"], "text": d.searchable_text()} for d in candidates]})
            active_evidence.clear()
            started = time.perf_counter()
            error, ranked = None, candidates
            try:
                async with asyncio.timeout(6):
                    ranked = await ranker.rank(case["query"], candidates)
                assert {d.product_id for d in ranked} == {d.product_id for d in candidates}
            except Exception as exc:
                error = type(exc).__name__
                ranked = candidates
            elapsed = (time.perf_counter() - started) * 1000
            returned = style_top5(ranked)
            scores = score(returned, case["gold"])
            relevant_in_pool = {d.row["productId"] for d in candidates} & set(case["gold"])
            ideal = sum(1/math.log2(i+2) for i in range(min(5, len(case["gold"]))))
            best_dcg = sum(1/math.log2(i+2) for i in range(min(5, len(relevant_in_pool))))
            row = {"id": identifier, "query": case["query"], "scores": scores,
                   "baseline_scores": baseline["scores"], "returned": returned,
                   "ranked_skus": [d.product_id for d in ranked], "rerank_ms": elapsed,
                   "success": error is None, "error": error, "response": dict(active_evidence),
                   "delta_ndcg": scores["ndcg_at_5"]-baseline["scores"]["ndcg_at_5"],
                   "pool_style_count": len({d.row["productId"] for d in candidates}),
                   "relevant_styles_in_pool": sorted(relevant_in_pool), "pool_ndcg_ceiling": best_dcg/ideal}
            rows.append(row)
            write_json(output / f"{identifier}-result.json", row)
            print(json.dumps({"id": identifier, "success": row["success"], "ndcg": scores["ndcg_at_5"],
                              "rerank_ms": round(elapsed, 1), "error": error}, ensure_ascii=False), flush=True)
        assert production_hashes() == before
        assert (digest(ROOT / ".env") if (ROOT / ".env").exists() else None) == env_before
        assert digest(source_path) == protocol["source_sha256"]
        assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
        metrics = {"hybrid": aggregate(list(baselines.values())), "hybrid_rerank_with_fallback": aggregate(rows),
                   "vector_reference": aggregate([r for r in source["rows"] if r["mode"] == "vector"])}
        summary = {"success": sum(r["success"] for r in rows), "failures": sum(not r["success"] for r in rows),
                   "improved": sum(r["delta_ndcg"]>1e-9 for r in rows), "worsened": sum(r["delta_ndcg"] < -1e-9 for r in rows),
                   "latency_p50_ms": percentile([r["rerank_ms"] for r in rows], .5),
                   "latency_p95_ms": percentile([r["rerank_ms"] for r in rows], .95),
                   "usage_total_tokens": sum(r["response"].get("usage", {}).get("total_tokens", 0) for r in rows),
                   "usage_reporting_requests": sum("total_tokens" in r["response"].get("usage", {}) for r in rows)}
        families = {family: {"hybrid": aggregate([baselines[r["id"]] for r in rows if cases[r["id"]]["family"] == family]),
                            "rerank": aggregate([r for r in rows if cases[r["id"]]["family"] == family])}
                    for family in sorted({c["family"] for c in cases.values()})}
        write_json(output / "report.json", {"protocol": protocol, "metrics": metrics, "summary": summary,
                   "families": families, "rows": rows, "production_unchanged": True, "env_unchanged": True})
        lines = [f"# 真实精排模型：{expected_count}题{split}组", "", f'模型：{config.reranker_model}；使用现有生产精排适配器，仅在离线实例中配置。',
                 "固定原混合top32 SKU及商品文本；未修改生产或.env。test组逐项核对配置与此前开发实验一致。", "",
                 "| 方案 | nDCG@5 | Precision@5 | Hit@5 |", "|---|---:|---:|---:|"]
        for name, m in metrics.items():
            lines.append(f'| {name} | {m["ndcg_at_5"]:.4f} | {m["precision_at_5"]:.1%} | {m["hit_at_5"]:.1%} |')
        lines += ["", f'成功{summary["success"]}/{expected_count}，失败{summary["failures"]}/{expected_count}；改善{summary["improved"]}题，下降{summary["worsened"]}题。',
                  f'新增精排延迟P50={summary["latency_p50_ms"]:.1f}ms，P95={summary["latency_p95_ms"]:.1f}ms。每题一次顺序请求，包含网络等待及首次连接，不是服务压测。',
                  f'供应商报告total_tokens合计{summary["usage_total_tokens"]}，有usage的请求数{summary["usage_reporting_requests"]}。未据此推算实际账单。', "",
                  "| 题号 | 原混合nDCG | 精排后nDCG | 候选池理想上限 | 新增耗时ms | 成功 |", "|---|---:|---:|---:|---:|---|"]
        for r in rows:
            lines.append(f'| {r["id"]} | {r["baseline_scores"]["ndcg_at_5"]:.4f} | {r["scores"]["ndcg_at_5"]:.4f} | {r["pool_ndcg_ceiling"]:.4f} | {r["rerank_ms"]:.1f} | {r["success"]} |')
        lines += ["", "## 限制", "", "开发组曾用于多次探索；原验证组的历史召回结果也已查看。此次固定精排配置作回归检查，不作为全新盲测或线上收益；标签尚未人工独立复核。",
                  "精排只能重排候选池内商品；如果正确款式未进入混合top32，精排无法补回。",
                  "失败会如实记录并保留原排名，不能把降级结果称作精排成功。本次不包含新召回、文本优化、款式融合或阈值调整。",
                  f'接口依据：[百炼文本排序文档]({API_DOC})。请求输入仅为冻结商品资料与构造题，不包含用户聊天或账户资料。']
        (output / "结果.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
        print(json.dumps({"metrics": metrics, "summary": summary}, ensure_ascii=False), flush=True)
    finally:
        await ranker.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    args = parser.parse_args()
    asyncio.run(main(args.output.resolve(), args.split))
