"""一条文档对应一个可选择的 SKU。目录记录参考价，库存由交易报价核验。"""
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SkuDocument:
    row: dict

    @property
    def product_id(self):
        # 复用 Globex 排序器的 ID 协议；商城按 SKU 保留不同颜色、价格的规格。
        return self.row["skuId"]

    @property
    def category(self):
        return self.row["category"]

    @property
    def versions(self):
        return ["catalog-v1"]

    def searchable_text(self):
        text = " ".join(str(self.row.get(field) or "") for field in (
            "skuId", "productId", "title", "specification", "description", "material", "category"
        ))

        return f"{text} 参考价 {self.row['priceCents'] / 100:.2f} 港元"

    def card(self):
        return {**self.row, "available": None, "priceSource": "catalog"}

    def index_payload(self):
        """把可筛选属性和向量一起保存，查询时直接传条件而不是 SKU 白名单。"""
        material = self.row.get("material") or ""
        capacity = self.row.get("capacityMl")
        return {"passage_id": self.product_id, "versions": self.versions,
                "category": self.category, "productType": self.row.get("productType") or "",
                "priceCents": int(self.row["priceCents"]), "material": material,
                "hasMaterial": bool(material),
                "capacityMl": int(capacity) if capacity is not None else None}


def load_documents(path: Path):
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    documents = []
    seen = set()
    for row in rows:
        sku = row["skuId"]
        if not sku or sku in seen:
            raise ValueError(f"商品资料中的 SKU 缺失或重复：{sku}")
        seen.add(sku)
        if row.get("active", True) and row.get("available", 1) != 0:
            documents.append(SkuDocument(row))
    return documents
