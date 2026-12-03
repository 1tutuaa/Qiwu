"""在临时副本上运行真实 BGE 与 Qdrant，记录每次启动实际编码和写入的 ID。"""
import argparse
import asyncio
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from qdrant_client import AsyncQdrantClient

from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.commerce.rag.index import KnowledgeIndex


async def measure(index):
    encoded, written = [], []
    ids = {p.searchable_text(): p.product_id for p in index.passages}
    encode = index._encode
    upsert = AsyncQdrantClient.upsert

    async def trace_encode(texts):
        vectors = await encode(texts)
        encoded.extend(ids[text] for text in texts)
        return vectors

    async def trace_upsert(client, collection, points, **kwargs):
        result = await upsert(client, collection, points=points, **kwargs)
        written.extend(p.payload["passage_id"] for p in points)
        return result

    # 只观察真实 I/O。首次建库、文件修改及重启都通过应用自己的 start 执行。
    with patch.object(index, "_encode", trace_encode), patch.object(AsyncQdrantClient, "upsert", trace_upsert):
        await index.start()
    assert index.local is not None and index.mode == "hybrid", index.degraded_reason
    return {"collection": index.collection, "encoded": encoded, "written": written}


async def run(report_file):
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.touch(exist_ok=False)
    report = {}
    config = Config()
    config.local_embedding_dir = config.data_dir / "models" / "bge-small-zh-v1.5"
    with TemporaryDirectory() as tmp:
        config.data_dir = Path(tmp) / "db"
        config.knowledge_dir = Path(shutil.copytree(config.knowledge_dir, Path(tmp) / "knowledge"))
        config.product_catalog = Path(shutil.copy(config.product_catalog, Path(tmp) / "catalog.json"))
        for step in ("cold_start", "unchanged_restart", "one_rule", "price_only", "final_restart"):
            if step == "one_rule":
                path = config.knowledge_dir / "platform.md"
                source = path.read_text(encoding="utf-8")
                before = "仅待付款订单可直接取消。"
                assert source.count(before) == 1
                path.write_text(source.replace(before, before + "可在详情页核对取消记录。"), encoding="utf-8")
            if step == "price_only":
                products = json.loads(config.product_catalog.read_text(encoding="utf-8"))
                kettle = next(p for p in products if p["skuId"] == "SKU1002")
                kettle["priceCents"] += 1
                config.product_catalog.write_text(json.dumps(products, ensure_ascii=False), encoding="utf-8")
            kb, catalog = KnowledgeIndex(config), ProductSearch(config)
            try:
                result = report[step] = {"knowledge": await measure(kb.vector_index), "products": await measure(catalog.vector)}
                hit = await kb.search("取消订单释放预占库存")
                clause = next(p for p in hit["evidence"] if p["id"] == "platform:3")
                result["new_rule_visible"] = "核对取消记录" in clause["content"]
                result["price_cents"] = catalog.detail("SKU1002", {})["products"][0]["priceCents"]
                capped = await catalog.search("水壶", "KITCHEN", {"maxPriceCents": 12900}, product_type="水壶")
                result["skus_with_old_price_cap"] = [p["skuId"] for p in capped["products"]]
                changed = step in {"price_only", "final_restart"}
                assert result["price_cents"] == (12901 if changed else 12900)
                assert result["skus_with_old_price_cap"] == ([] if changed else ["SKU1002"])
                assert result["new_rule_visible"] == (step in {"one_rule", "price_only", "final_restart"})
                for group in ("knowledge", "products"):
                    if step == "cold_start":
                        docs = kb.passages if group == "knowledge" else catalog.documents
                        expected = [p.product_id for p in docs]
                    else:
                        expected = ["platform:3"] if (group, step) == ("knowledge", "one_rule") else []
                    assert result[group]["collection"] == report["cold_start"][group]["collection"]
                    assert result[group]["encoded"] == result[group]["written"] == expected
            finally:
                await kb.close()
                await catalog.close()
                report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS: cold build, reuse, one changed clause, price-only change and subsequent restart")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    asyncio.run(run(parser.parse_args().output))
