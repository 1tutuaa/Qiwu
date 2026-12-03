"""商品混合检索主链：目录资格过滤 → BM25/向量两路召回 → 加权 RRF → 可选精排 → SKU 卡片。"""
import asyncio
import math
import re

from app.infrastructure.retrieval.bm25 import bm25_rank, reciprocal_rank_fusion
from .filters import ProductFilter, PRODUCT_PAYLOAD_INDEXES
from ..errors import BusinessError
from ..rag.vector import VectorIndex
from .documents import load_documents
from .rerank import ProductReranker


VOLUME = re.compile(r"(\d+(?:\.\d+)?)\s*(毫升|公升|升|ml(?![a-z])|l(?![a-z]))", re.I)


def unit_volume(row):
    """目录里的 330毫升 × 8 按一罐 330 毫升比较。相同容量沿用检索顺序。"""
    if row.get("capacityMl") is not None:
        return row["capacityMl"]
    for field in ("title", "specification"):
        match = VOLUME.search(row.get(field) or "")
        if match:
            amount, unit = match.groups()
            return float(amount) * (1 if unit.lower() in ("毫升", "ml") else 1000)
    return None


def sort_by_unit_size(ranked, query, order):
    # 泛关键词可能同时召回其他品牌。用户点名的品牌先排，再按实际容量比较。
    def key(doc):
        brand = doc.row.get("brand") or ""
        brand_match = bool(brand and brand.casefold() in query.casefold())
        volume = unit_volume(doc.row)
        return (not brand_match, volume is None, (volume or 0) * (-1 if order == "large_first" else 1))
    return sorted(ranked, key=key)


class ProductSearch:
    def __init__(self, config):
        self.vector_weight = config.product_vector_weight
        if not math.isfinite(self.vector_weight) or self.vector_weight <= 0:
            raise ValueError("商品向量融合权重必须是有限正数")
        self.documents = load_documents(config.product_catalog)
        self.product_types = frozenset(doc.row["productType"] for doc in self.documents if doc.row.get("productType"))
        self.categories = sorted({doc.category for doc in self.documents} - {"ALL"})
        self.by_sku = {doc.product_id.upper(): doc for doc in self.documents}
        self.vector = VectorIndex(config, self.documents, namespace="products",
                                  payload_indexes=PRODUCT_PAYLOAD_INDEXES)
        self.reranker = ProductReranker(config) if config.reranker_url and config.reranker_model else None

    async def start(self):
        await self.vector.start()

    async def close(self):
        try:
            await self.vector.close()
        finally:
            if self.reranker:
                await self.reranker.close()

    def detail(self, sku, filters, category="ALL", product_type=""):
        doc = self.by_sku.get(sku.upper())
        if doc is None:
            raise BusinessError("PRODUCT_UNAVAILABLE", "导购目录没有这个 SKU，请核对编号")
        conditions = ProductFilter.from_request(category, filters, [product_type] if product_type else [])
        eligible = conditions.matches(doc.row)
        return {"products": [doc.card()] if eligible else [], "constraint_conflict": not eligible,
                "nextCursor": None, "retrieval_mode": "exact_sku"}

    async def search(self, query, category, filters, after="", product_type=None, *, preferences=""):
        query = query.strip()
        if re.fullmatch(r"SKU[A-Z0-9_-]+", query, re.I):
            return self.detail(query, filters, category, (product_type or "").strip())

        conditions = self.filter_for(query, category, filters, product_type)
        eligible = [doc for doc in self.documents if conditions.matches(doc.row)]
        preferences = preferences.strip()
        ranking_query = "。".join(part for part in (query, preferences) if part)
        if re.fullmatch(r"P\d+", query, re.I):
            ranked = [doc for doc in eligible if doc.row["productId"].upper() == query.upper()]
            mode, reason = "exact_product", None
        elif not ranking_query or not eligible:
            ranked = sorted(eligible, key=lambda doc: doc.product_id)
            mode, reason = "catalog_filter", None
        else:
            ranked, mode, reason = await self._recall(query, eligible, ranking_query, conditions)
            if not query:
                # 只有过滤条件和偏好时，即使语义召回未命中，也保留合格商品供翻页。
                seen = {doc.product_id for doc in ranked}
                ranked.extend(doc for doc in sorted(eligible, key=lambda d: d.product_id) if doc.product_id not in seen)

        status = "not_configured" if self.reranker is None else "not_attempted"
        if self.reranker and ranked and mode in {"bm25", "hybrid_rrf"}:
            try:
                async with asyncio.timeout(6):
                    ranked = await self.reranker.rank(ranking_query, ranked[:32]) + ranked[32:]
                status = "success"
            except Exception:
                status = "failed"

        # 游标标识已展示的末尾 SKU；排序范围是整个候选池，而不是先截一页再排序。
        if filters.get("unitSizeOrder") in {"large_first", "small_first"}:
            ranked = sort_by_unit_size(ranked, query, filters["unitSizeOrder"])
        ids = [doc.product_id for doc in ranked]
        if after and after not in ids:
            raise BusinessError("CURSOR_EXPIRED", "查询条件或候选已变化，请从第一页重新搜索")
        offset = ids.index(after) + 1 if after else 0
        page = ranked[offset:offset+8]
        return {"products": [doc.card() for doc in page],
                "nextCursor": page[-1].product_id if offset + len(page) < len(ranked) else None,
                "retrieval_mode": mode, "vector_notice": reason, "rerank_status": status,
                "total_candidates": len(ranked), "filters": filters}

    def filter_for(self, query, category, filters, product_type=None):
        """明确的类型才作为硬条件，不能用句子里的任意子串猜类型。

        例如“无蔗糖豆浆”包含“糖”，但不能据此只搜索糖果。
        未传类型时，仅接受整个查询恰好等于目录类型；复杂句交给检索排序。
        显式传空字符串表示不限定类型，显式类型仍作为严格筛选条件。
        """
        if product_type is None:
            selected = query.strip() if query.strip() in self.product_types else ""
        else:
            selected = product_type.strip()
        return ProductFilter.from_request(category, filters, [selected] if selected else [])

    async def _recall(self, query, eligible, ranking_query, conditions):
        # 模型只提供查询词和约束。Java HTTP 客户端不进入这个模块。
        lexical = bm25_rank(query, eligible)[:32]
        by_id = {doc.product_id: doc for doc in eligible}
        if self.vector.mode != "hybrid":
            return [doc for _, doc in lexical], "bm25", self.vector.degraded_reason
        try:
            async with asyncio.timeout(8):
                # 数据库按字段条件召回；by_id 仅在返回后映射当前目录并防御性核对资格。
                hits = await self.vector.search(ranking_query, "ALL", "catalog-v1",
                                                query_filter=conditions.to_qdrant(), limit=32)
            # 近邻查询即使商品完全无关也会返回结果。门槛绑定本地 BGE 的余弦分数，
            # 在融合前生效；不把不同供应商或 RRF 分数当作同一尺度。
            floor = .45 if self.vector.local is not None else None
            semantic = [(hit.score, by_id[hit.payload["passage_id"]]) for hit in hits
                        if hit.payload["passage_id"] in by_id and (floor is None or hit.score >= floor)]
        except Exception as error:
            status = getattr(error, "status_code", None)
            reason = f"embedding_http_{status}" if status else type(error).__name__
            return [doc for _, doc in lexical], "bm25", reason
        # BM25 固定为 1，向量权重由开发题选择后冻结；不根据验证题逐题改权重。
        fused = reciprocal_rank_fusion(lexical, semantic, weights=(1.0, self.vector_weight))
        return [doc for _, doc in fused[:32]], "hybrid_rrf", None
