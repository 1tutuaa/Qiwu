"""商品筛选条件：同一份条件同时供 Python 和 Qdrant 使用。"""
from dataclasses import dataclass

from qdrant_client import models


@dataclass(frozen=True)
class ProductFilter:
    """保存业务条件，不把合格商品展开成一长串 SKU 编号。

    BM25 在 Python 中用 matches 筛选；向量搜索把 to_qdrant 的条件交给
    Qdrant 执行。两条分支使用同一个对象，避免价格、类型等条件遗漏。
    """
    category: str = "ALL"
    product_types: frozenset[str] = frozenset()
    max_price_cents: int | None = None
    material: str = ""
    excluded_materials: tuple[str, ...] = ()
    min_capacity_ml: int | None = None

    @classmethod
    def from_request(cls, category, filters, product_types=()):
        return cls(
            category=category, product_types=frozenset(product_types),
            max_price_cents=filters.get("maxPriceCents"),
            material=filters.get("material") or "",
            excluded_materials=tuple(filters.get("excludedMaterials") or ()),
            min_capacity_ml=filters.get("minCapacityMl"),
        )

    def matches(self, product):
        """精确查询和 BM25 使用；缺少属性不能被推断成满足条件。"""
        material = product.get("material") or ""
        capacity = product.get("capacityMl")
        return (
            self.category in ("ALL", product["category"])
            and (not self.product_types or product.get("productType") in self.product_types)
            and (self.max_price_cents is None or int(product["priceCents"]) <= self.max_price_cents)
            and (not self.material or material == self.material)
            and (not self.excluded_materials or
                 (bool(material) and material not in self.excluded_materials))
            and (self.min_capacity_ml is None or
                 (capacity is not None and int(capacity) >= self.min_capacity_ml))
        )

    def to_qdrant(self):
        """数据库直接按字段筛选，再在合格商品中取向量近邻。"""
        must = [models.FieldCondition(key="versions", match=models.MatchValue(value="catalog-v1"))]
        must_not = []
        if self.category != "ALL":
            must.append(models.FieldCondition(key="category", match=models.MatchValue(value=self.category)))
        if self.product_types:
            must.append(models.FieldCondition(key="productType",
                                              match=models.MatchAny(any=sorted(self.product_types))))
        if self.max_price_cents is not None:
            must.append(models.FieldCondition(key="priceCents", range=models.Range(lte=self.max_price_cents)))
        if self.material:
            must.append(models.FieldCondition(key="material", match=models.MatchValue(value=self.material)))
        if self.excluded_materials:
            # 只有“不是塑料”还不够：材质未标注的商品也不能声称符合要求。
            must.append(models.FieldCondition(key="hasMaterial", match=models.MatchValue(value=True)))
            must_not.append(models.FieldCondition(
                key="material", match=models.MatchAny(any=list(self.excluded_materials))))
        if self.min_capacity_ml is not None:
            must.append(models.FieldCondition(key="capacityMl", range=models.Range(gte=self.min_capacity_ml)))
        return models.Filter(must=must, must_not=must_not or None)


def matches_constraints(product, filters):
    """供工具和离线审核复用的属性筛选入口。"""
    return ProductFilter.from_request("ALL", filters).matches(product)


# 独立 Qdrant 服务对这些字段建立索引。整数价格使用港仙，避免浮点金额比较。
PRODUCT_PAYLOAD_INDEXES = {
    "versions": models.PayloadSchemaType.KEYWORD,
    "category": models.PayloadSchemaType.KEYWORD,
    "productType": models.PayloadSchemaType.KEYWORD,
    "priceCents": models.PayloadSchemaType.INTEGER,
    "material": models.PayloadSchemaType.KEYWORD,
    "hasMaterial": models.PayloadSchemaType.BOOL,
    "capacityMl": models.PayloadSchemaType.INTEGER,
}
