"""把香港消委会价格快照转为 Agent 目录和 MySQL 初始目录。"""
import argparse
import json
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESOURCE = ROOT / "backend/shop-server/src/main/resources/commerce"
CATALOG = ROOT / "agent/knowledge/catalog/products.json"


def sql_value(value):
    if isinstance(value, int):
        return str(value)
    # 十六进制字面量避免商品名称中的引号、反斜杠和换行干扰 MySQL 或 Spring 脚本解析。
    return "X'" + value.encode("utf-8").hex() + "'"


def insert_rows(table, columns, rows):
    for start in range(0, len(rows), 200):
        values = ["(" + ",".join(map(sql_value, row)) + ")" for row in rows[start:start + 200]]
        yield f"INSERT IGNORE INTO {table} ({columns}) VALUES\n" + ",\n".join(values) + ";"


def convert(source):
    products, skus, catalog = [], [], []
    seen_products, seen_skus = set(), set()
    for product in json.loads(source.read_text(encoding="utf-8-sig")):
        code = str(product["code"])
        path = [product[key]["zh-Hans"].strip() for key in ("cat1Name", "cat2Name", "cat3Name")]
        brand = product["brand"]["zh-Hans"].strip()
        title = product["name"]["zh-Hans"].strip()
        if code in seen_products or not title or not all(path) or not product["prices"]:
            raise ValueError(f"重复商品或资料缺失：{code}")
        seen_products.add(code)
        description = " · ".join(filter(None, [brand, " > ".join(path)]))
        products.append((code, title, path[0], description, 1))
        for offer in product["prices"]:
            merchant = offer["supermarketCode"]
            sku = f"SKUHK-{code}-{merchant}"
            cents = Decimal(offer["price"]) * 100
            if sku in seen_skus or cents <= 0 or cents != cents.to_integral_value():
                raise ValueError(f"报价无效：{sku}")
            seen_skus.add(sku)
            specification = f"{brand} · {merchant}" if brand else merchant
            skus.append((sku, code, specification, int(cents), 1, 10))  # 本机演示库存，重复导入不补回已消耗数量。
            catalog.append(dict(productId=code, skuId=sku, title=title, brand=brand,
                                category=path[0], categoryPath=path, productType=path[2],
                                specification=specification, description=description,
                                merchant=merchant, currency="HKD", priceCents=int(cents), active=True))
    statements = [
        "UPDATE shop_product SET active=FALSE WHERE id IN ('P1001','P1002','P1003','P1004','P1005','P1006');",
        "UPDATE shop_sku SET active=FALSE WHERE id IN ('SKU1001W','SKU1001G','SKU1002','SKU1003','SKU1004','SKU1005','SKU1006');",
        *insert_rows("shop_product", "id,title,category,description,active", products),
        *insert_rows("shop_sku", "id,product_id,specification,price_cents,active,available", skus),
    ]
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (RESOURCE / "pricewatch.sql").write_text("\n".join(statements) + "\n", encoding="utf-8")
    print(f"{len(products)} products / {len(skus)} merchant prices")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    convert(parser.parse_args().source)


