"""用真实 Qdrant 验证两条检索分支的筛选结果，以及旧 payload 的增量补齐。"""
import hashlib
from uuid import NAMESPACE_URL, uuid5

import pytest
from qdrant_client import AsyncQdrantClient, models

from app.commerce.catalog.documents import SkuDocument
from app.commerce.catalog.filters import ProductFilter
from app.infrastructure.retrieval.sync import sync_points


def documents():
    facts = [
        ("A", "KITCHEN", "杯", 100, "玻璃", 300),
        ("B", "KITCHEN", "杯", 200, "塑料", 500),
        ("C", "KITCHEN", "杯", 150, None, None),
        ("D", "LIVING", "杯", 0, "钢", 0),
        ("E", "KITCHEN", "壶", 250, "玻璃", 1000),
        ("F", "KITCHEN", "杯", 90, "", 100),
        ("G", "ALL", "杯", 80, "玻璃", 200),
    ]
    return [SkuDocument({"skuId": sku, "productId": sku, "title": "测试商品",
                         "category": category, "productType": kind, "priceCents": price,
                         "material": material, "capacityMl": capacity})
            for sku, category, kind, price, material, capacity in facts]


@pytest.mark.asyncio
async def test_native_filter_matches_expected_business_boundaries(tmp_path):
    rows = documents()
    client = AsyncQdrantClient(path=str(tmp_path / "qdrant"))
    async def encode(texts):
        return [[1.0, .5] for _ in texts]
    try:
        await sync_points(client, "test", rows, encode)
        checks = [
            (ProductFilter(), set("ABCDEFG")),
            (ProductFilter(category="KITCHEN"), set("ABCEF")),
            (ProductFilter(max_price_cents=100), set("ADFG")),
            (ProductFilter(max_price_cents=0), {"D"}),
            (ProductFilter(material="玻璃"), set("AEG")),
            (ProductFilter(excluded_materials=("塑料",)), set("ADEG")),
            (ProductFilter(min_capacity_ml=300), set("ABE")),
            (ProductFilter(min_capacity_ml=0), set("ABDEFG")),
            (ProductFilter(product_types=frozenset({"壶"})), {"E"}),
            (ProductFilter(category="KITCHEN", product_types=frozenset({"杯"}),
                           max_price_cents=150, excluded_materials=("塑料",), min_capacity_ml=200), {"A"}),
            (ProductFilter(material="塑料", excluded_materials=("塑料",)), set()),
            (ProductFilter(category="MISSING"), set()),
        ]
        for conditions, expected in checks:
            result, _ = await client.scroll("test", scroll_filter=conditions.to_qdrant(), limit=100)
            assert {p.payload["passage_id"] for p in result} == expected
            assert {d.product_id for d in rows if conditions.matches(d.row)} == expected
            assert "passage_id" not in str(conditions.to_qdrant())
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_existing_vectors_gain_filter_fields_and_follow_metadata_changes(tmp_path):
    rows = documents()[:2]
    client = AsyncQdrantClient(path=str(tmp_path / "qdrant"))
    encoded = []
    async def encode(texts):
        encoded.extend(texts)
        return [[1.0, .5] for _ in texts]
    try:
        # 模拟旧集合：向量和文本指纹已有，但还没有价格、材质、容量等筛选字段。
        await client.create_collection("test", vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE))
        await client.upsert("test", points=[
            models.PointStruct(id=str(uuid5(NAMESPACE_URL, d.product_id)), vector=[1.0, .5],
                               payload={"passage_id": d.product_id, "category": d.category,
                                        "versions": d.versions,
                                        "text_sha256": hashlib.sha256(d.searchable_text().encode()).hexdigest()})
            for d in rows])
        await sync_points(client, "test", rows, encode)
        assert not encoded  # 只是补筛选属性，不用重算没有变化的正文。
        points, _ = await client.scroll("test", limit=10)
        assert all("priceCents" in p.payload and "hasMaterial" in p.payload for p in points)
        rows[0].row["capacityMl"] = 800
        rows[0].row["productType"] = "壶"
        await sync_points(client, "test", rows[:1], encode)
        assert not encoded
        points, _ = await client.scroll("test", scroll_filter=ProductFilter(
            product_types=frozenset({"壶"}), min_capacity_ml=800).to_qdrant(), limit=10)
        assert [p.payload["passage_id"] for p in points] == ["A"]
        assert (await client.count("test")).count == 1
        # 价格属于现有嵌入正文，改价既更新筛选字段，也按原有规则更新向量。
        rows[0].row["priceCents"] = 300
        await sync_points(client, "test", rows[:1], encode)
        assert len(encoded) == 1
        points, _ = await client.scroll("test", scroll_filter=ProductFilter(max_price_cents=100).to_qdrant())
        assert not points
    finally:
        await client.close()
