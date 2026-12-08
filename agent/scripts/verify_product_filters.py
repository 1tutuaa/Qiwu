"""小范围验证字段过滤和查询耗时，不计算题集准确率，不运行全量评测。

复用原题集五道题，比较隔离本地模式、独立服务与历史返回结果。
服务端使用独立集合；从同一模型的本地向量快照准备测试索引，避免重复计算全目录向量。
"""
import argparse
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import time
import uuid

from qdrant_client import AsyncQdrantClient, models

from app.commerce.catalog.filters import ProductFilter, PRODUCT_PAYLOAD_INDEXES
from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.infrastructure.retrieval.sync import ensure_payload_indexes
from scripts.eval_product_retrieval import copy_product_index, source_fingerprints

ROOT = Path(__file__).resolve().parents[1]
CASE_IDS = ("P01-paraphrase", "P08-price_filter", "P09-price_filter", "X01", "N05")


async def seed_server(local, server):
    """只初始化本次验证专用的新集合；不修改生产集合或原始本地索引。"""
    key = local.vector._embedding_key()
    collection = f"{server.vector.config.qdrant_prefix}_products_{key}"
    remote = AsyncQdrantClient(url=server.vector.config.qdrant_url,
                               api_key=server.vector.config.qdrant_api_key or None)
    try:
        if await remote.collection_exists(collection):
            raise ValueError("验证集合已存在，拒绝覆盖")
        vectors = (await local.vector.vector.get_collection(local.vector.collection)).config.params.vectors
        await remote.create_collection(collection, vectors_config=vectors)
        await ensure_payload_indexes(remote, collection, PRODUCT_PAYLOAD_INDEXES)
        offset = None
        while True:
            points, offset = await local.vector.vector.scroll(
                local.vector.collection, limit=128, offset=offset, with_vectors=True, with_payload=True)
            if points:
                await remote.upsert(collection, points=[
                    models.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points], wait=True)
            if offset is None:
                break
        assert (await remote.count(collection)).count == len(local.documents)
    finally:
        await remote.close()


async def main(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    settings = Config.load()
    if not settings.qdrant_url:
        raise ValueError("此验证需要独立 Qdrant 服务，请配置 SHOP_QDRANT_URL")
    fixture = ROOT / "eval/product-retrieval/v1"
    manifest = json.loads((fixture / "manifest.json").read_text(encoding="utf-8"))
    corpus = ROOT / manifest["corpus"]
    assert hashlib.sha256(corpus.read_bytes()).hexdigest() == manifest["corpus_sha256"]
    assert hashlib.sha256((fixture / "cases.json").read_bytes()).hexdigest() == manifest["cases_sha256"]
    cases = [c for c in json.loads((fixture / "cases.json").read_text(encoding="utf-8")) if c["id"] in CASE_IDS]
    previous = json.loads((ROOT / "eval/verification/product-retrieval-20261116-v1/report.json").read_text(encoding="utf-8"))
    baseline = {r["id"]: r for r in previous["rows"] if r["mode"] == "hybrid"}
    before = source_fingerprints()
    report = {"scope": "five-query smoke, not full evaluation", "cases": [],
              "corpus_sha256": manifest["corpus_sha256"], "sources": before}
    with tempfile.TemporaryDirectory(prefix="qiwu-filter-smoke-") as temporary:
        data = Path(temporary)
        copy_product_index(settings.data_dir, data)
        config = replace(settings, data_dir=data, product_catalog=corpus,
                         knowledge_dir=ROOT / "eval/agent-scenarios/v1/knowledge",
                         local_embedding_dir=settings.local_embedding_dir or settings.data_dir / "models/bge-small-zh-v1.5",
                         qdrant_url="", qdrant_prefix="shop", tavily_api_key="", chat_rate_limit_enabled=False)
        local = ProductSearch(config)
        remote_config = replace(config, qdrant_url=settings.qdrant_url,
                                qdrant_prefix="filter_smoke_" + uuid.uuid4().hex[:12])
        server = ProductSearch(remote_config)
        try:
            await local.start()
            assert local.vector.mode == "hybrid", local.vector.degraded_reason
            await seed_server(local, server)
            await server.start()
            assert server.vector.mode == "hybrid", server.vector.degraded_reason
            schema = (await server.vector.vector.get_collection(server.vector.collection)).payload_schema
            assert set(PRODUCT_PAYLOAD_INDEXES) <= set(schema)
            report["server_collection"] = server.vector.collection
            report["indexed_fields"] = sorted(schema)
            # 一条预热查询；不把初始化、首次编码器加载混入时延。
            for catalog in (local, server):
                await catalog.search("面包", "ALL", {})
            for case in cases:
                conditions = local.filter_for(case["query"], case["category"], case["filters"])
                # 用数据库 scroll 审核所有合格 ID，确认筛选在取 top-k 之前正确生效。
                actual, offset = set(), None
                while True:
                    points, offset = await server.vector.vector.scroll(server.vector.collection,
                        scroll_filter=conditions.to_qdrant(), limit=256, offset=offset, with_vectors=False)
                    actual.update(p.payload["passage_id"] for p in points)
                    if offset is None:
                        break
                expected = {d.product_id for d in local.documents if conditions.matches(d.row)}
                assert actual == expected, case["id"]
                row = {"id": case["id"], "query": case["query"], "eligible_count": len(actual),
                       "native_filter_equals_python": True,
                       "baseline_ms": baseline[case["id"]]["elapsed_ms"]}
                for name, catalog in (("local", local), ("server", server)):
                    started = time.perf_counter()
                    result = await catalog.search(case["query"], case["category"], case["filters"])
                    row[name] = {"elapsed_ms": (time.perf_counter() - started) * 1000,
                                 "sku_ids": [p["skuId"] for p in result["products"]],
                                 "retrieval_mode": result["retrieval_mode"]}
                old_ids = [p["skuId"] for p in baseline[case["id"]]["returned"]]
                row["matches_previous_order"] = {name: row[name]["sku_ids"] == old_ids for name in ("local", "server")}
                report["cases"].append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
            if args.model_smoke:
                from app.commerce.models.chat import ChatModel
                from app.commerce.rag.index import KnowledgeIndex
                from scripts.agent_eval.runtime import Context
                knowledge = KnowledgeIndex(remote_config)
                model = ChatModel(remote_config)
                context = Context(output, {"id": "QDRANT-SMOKE"}, 1, remote_config, server, knowledge, model,
                                  {"1001": "Bearer fixture-user-1001"}, business_backend="frozen")
                try:
                    await knowledge.start()
                    assert knowledge.mode == "hybrid", knowledge.degraded_reason
                    result = await context.chat("帮我搜索卡乐B宅卡B原味薯条，最多30港元，展示商品即可。")
                    searches = [e for e in context.recorder.events if e["kind"] == "tool"
                                and e.get("name") == "product_search_tool"]
                    succeeded = [e for e in searches if e.get("output", {}).get("products")]
                    assert succeeded, "真实模型没有完成商品搜索，请查看轨迹"
                    assert all(p["priceCents"] <= 3000 for e in succeeded for p in e["output"]["products"])
                    assert all(e["output"].get("retrieval_mode") == "hybrid_rrf" for e in succeeded)
                    report["model_smoke"] = {"passed": True, "business_backend": "frozen",
                                             "search_calls": len(searches),
                                             "result": result}
                finally:
                    await context.cleanup()
                    await knowledge.close()
                    await model.close()
            report["sources_stable"] = before == source_fingerprints()
            assert report["sources_stable"]
            (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        finally:
            # 仅移除本次自动生成的验证集合，不触碰 shop_* 生产集合。
            if server.vector.vector:
                for namespace in ("products", "knowledge"):
                    collection = f"{remote_config.qdrant_prefix}_{namespace}_{local.vector._embedding_key()}"
                    if await server.vector.vector.collection_exists(collection):
                        await server.vector.vector.delete_collection(collection)
            await server.close()
            await local.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-smoke", action="store_true")
    asyncio.run(main(parser.parse_args()))
