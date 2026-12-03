"""验证 SKU 粒度的全目录召回、RRF、重排降级与真实 HTTP 协议解析。"""
from types import SimpleNamespace
import httpx
import pytest
from app.commerce.config import Config, ROOT

TEST_CATALOG = ROOT / "tests/fixtures/legacy-shop/products.json"
from app.commerce.catalog.search import ProductSearch, sort_by_unit_size
from app.commerce.catalog.rerank import ProductReranker


def test_unit_size_compares_single_container_and_keeps_unknown_specs_last():
    def product(title, **fields):
        return SimpleNamespace(row={"title": title, "brand": "七喜", **fields})
    cans = product("330毫升 × 8")
    small = product("1.25L装")
    large = product("樽装 2公升")
    known = product("樽装", capacityMl=1500)
    unknown = product("容量待确认")
    candidates = [unknown, cans, small, large, known]
    assert sort_by_unit_size(candidates, "七喜", "large_first") == [large, known, small, cans, unknown]
    assert sort_by_unit_size(candidates, "七喜", "small_first") == [cans, small, known, large, unknown]


@pytest.mark.asyncio
async def test_vector_only_candidate_and_structured_filter_survive_fusion(tmp_path):
    catalog = ProductSearch(Config(data_dir=tmp_path, product_catalog=TEST_CATALOG))
    class Vector:
        mode = "hybrid"
        local = None
        async def search(self, query, category, version, *, query_filter, limit):
            conditions = query_filter.model_dump(exclude_none=True)
            assert {c["key"] for c in conditions["must"]} == {"versions", "category", "priceCents"}
            assert next(c for c in conditions["must"] if c["key"] == "priceCents")["range"]["lte"] == 24000
            assert "passage_id" not in str(conditions)
            return [SimpleNamespace(score=.91,payload={"passage_id":"SKU1001W"})]
    catalog.vector = Vector()
    result = await catalog.search("预约烹饪", "KITCHEN", {"maxPriceCents":24000})
    assert result["retrieval_mode"] == "hybrid_rrf"
    assert result["products"][0]["skuId"] == "SKU1001W"
    assert result["products"][0]["available"] is None


@pytest.mark.asyncio
async def test_explicit_type_and_rerank_failure_preserve_filtered_ranking(tmp_path):
    catalog = ProductSearch(Config(data_dir=tmp_path, product_catalog=TEST_CATALOG))
    class Broken:
        async def rank(self, query, candidates):
            assert all(d.row["productType"] == "电饭煲" for d in candidates)
            raise TimeoutError
    catalog.reranker = Broken()
    result = await catalog.search("小厨房电饭煲","ALL",{},product_type="电饭煲")
    assert result["rerank_status"] == "failed"
    assert {p["skuId"] for p in result["products"]} == {"SKU1001G","SKU1001W"}
    assert not (await catalog.search("电饭煲","ALL",{"maxPriceCents":20000}))["products"]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol",["flat","dashscope"])
async def test_reranker_orders_by_document_index_and_rejects_partial_response(protocol,tmp_path):
    cfg = Config(data_dir=tmp_path,reranker_url="http://ranker.test",reranker_model="fixture",reranker_protocol=protocol)
    ranker = ProductReranker(cfg)
    rows = ProductSearch(Config(data_dir=tmp_path, product_catalog=TEST_CATALOG)).documents[:2]
    outputs = [[{"index":1,"relevance_score":.9},{"index":0,"relevance_score":.4}],
               [{"index":1,"relevance_score":.9}]]
    def handle(request):
        assert request.url.path == "/rerank"
        result={"results":outputs.pop(0)}
        return httpx.Response(200,json={"output":result} if protocol=="dashscope" else result)
    await ranker.client.aclose()
    ranker.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        assert await ranker.rank("电饭煲",rows) == rows[::-1]
        with pytest.raises(ValueError):
            await ranker.rank("电饭煲",rows)
    finally:
        await ranker.close()


@pytest.mark.asyncio
async def test_soft_preferences_reach_vector_and_reranker_without_excluding_alternatives(tmp_path):
    from app.commerce.persistence.store import Store
    from app.commerce.tools.catalog import build_catalog_tools

    catalog = ProductSearch(Config(data_dir=tmp_path, product_catalog=TEST_CATALOG))
    calls = []

    class Vector:
        mode, local = "hybrid", None
        async def search(self, query, category, version, *, query_filter, limit):
            calls.append(query)
            conditions = query_filter.model_dump(exclude_none=True)
            assert {c["key"] for c in conditions["must"]} == {"versions", "productType"}
            assert next(c for c in conditions["must"] if c["key"] == "productType")["match"]["any"] == ["电饭煲"]
            return []

    class Ranker:
        async def rank(self, query, docs):
            calls.append(query)
            return list(reversed(docs))

    catalog.vector, catalog.reranker = Vector(), Ranker()
    tool = build_catalog_tools(catalog, Store(tmp_path / "s.db"), "buyer", "session")[0]
    result = await tool.ainvoke({"query": "电饭煲", "productType": "电饭煲", "preferences": "最好是玻璃材质，200元左右"})
    assert calls == ["电饭煲。最好是玻璃材质，200元左右"] * 2
    assert {p["skuId"] for p in result["products"]} == {"SKU1001W", "SKU1001G"}
    assert result["filters"]["maxPriceCents"] is None and not result["filters"]["material"]

@pytest.mark.asyncio
async def test_product_tool_offers_and_searches_new_catalog_category(tmp_path):
    import json
    from app.commerce.persistence.store import Store
    from app.commerce.tools.catalog import build_catalog_tools

    rows = json.loads(TEST_CATALOG.read_text(encoding="utf-8-sig"))
    rows[0]["category"] = "SPORTS"
    path = tmp_path / "products.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    catalog = ProductSearch(Config(product_catalog=path, data_dir=tmp_path))
    try:
        tool = build_catalog_tools(catalog, Store(tmp_path / "store.db"), "buyer", "session")[0]
        assert "SPORTS" in tool.args["category"]["enum"]
        page = await tool.ainvoke({"category": "SPORTS"})
        assert [p["skuId"] for p in page["products"]] == [rows[0]["skuId"]]
    finally:
        await catalog.close()
