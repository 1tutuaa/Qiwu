"""冻结商品检索题目和参考答案；不运行任何检索，不根据排名反推金标。

标签由目录事实和人工编写的查询构成，当前作者是编码助手，尚未经独立人工复核。
同一商品的多个商户 SKU 全部纳入答案；价格条件只筛选目录快照参考价。
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random


ROOT = Path(__file__).resolve().parents[1]

# 固定商品及保留品牌、包装规格的自然语言改写；相邻规格是目录中的真实干扰项。
# 不把笼统的“早餐吃什么”强行标成只有一个商品正确。
INTENTS = [
    ("P000003983", "Baker's Choice 去掉面包边的三明治麦面包，六片一包"),
    ("P000003984", "Baker's Choice 特级切片面包，一袋八片"),
    ("P000003985", "Baker's Choice 全麦切片面包，一袋八片"),
    ("P000002564", "桂格快熟的整片燕麦，八百克装"),
    ("P000002371", "大排档冲泡型百分百豆浆，不额外添加蔗糖，每袋二十克共八袋"),
    ("P000000122", "维记钙含量高、脂肪少的牛奶饮品，二百三十六毫升小包装"),
    ("P000001740", "蒙牛脂肪少、钙含量高的奶类饮品，一升一盒共三盒"),
    ("P000000537", "桜城牌日本品种的圆粒珍珠大米，五公斤装"),
    ("P000002939", "卡乐B宅卡B原味土豆条，每小袋十八克，共五袋"),
    ("P000002254", "刀唛纯正菜籽食用油，七百五十毫升装，芥花籽那款"),
    ("P000002963", "李锦记双璜醇酿的头道酱油，半升装"),
    ("P000005155", "适齿美急救牙肉萎缩系列，细小刷头软刷毛的牙刷，单支装"),
    ("P000005316", "白威宝清雅花香味的浓缩衣物清洁液，三升装"),
    ("P000003884", "Meadows 经过蒸馏的饮用水，一点五升装"),
    ("P000003292", "皇冠棉柔舒适厕纸，爽身粉香味，三层十卷"),
    ("P000005037", "Allie 持采UV水凝乳，SPF50+和PA++++，九十克防晒"),
    ("P000000655", "爽浪不含糖的超凉薄荷口香糖，二十粒袋装二十八克"),
    ("P000002358", "西莎牛肉加蔬菜的狗罐头，一百克一份"),
    ("P000000729", "芝司乐原味高钙奶酪片，十二片合计二百五十克"),
    ("P000003885", "Meadows 经过蒸馏的饮用水，五点五升大包装"),
]

# 此类问题允许多个商品正确。用完整商品类型列出可复核的相关集合，
# 因而 Recall@5 天然受相关集合大小影响，报告必须与精确规格题分开。
PURPOSES = [
    ("brush", "清洁牙齿用的手动刷子，不用电池", ["牙刷"]),
    ("softener", "衣服洗完后让布料柔软的护理液", ["柔顺剂"]),
    ("dark_soy", "做红烧菜给肉上深色的酱油", ["老抽"]),
    ("shampoo", "用来把头发和头皮洗干净的液体", ["洗发乳 / 洗发露 / 洗发水 / 洗头水", "洗发水 / 洗发露 / 洗发乳"]),
    ("toilet", "上厕所用的卷纸", ["卫生纸 / 厕纸"]),
    ("dog_can", "给小狗吃的罐装湿粮", ["罐装狗粮"]),
    ("distilled", "不加矿物质的纯蒸馏饮用水", ["纯蒸馏水"]),
    ("sun", "户外涂在皮肤上防紫外线的用品", ["防晒用品"]),
]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def freeze(destination):
    if destination.exists():
        raise ValueError("冻结目录已存在；修改标签应创建新版本，不能覆盖原始样本")
    corpus = ROOT / "eval/agent-scenarios/v1/products.json"
    rows = json.loads(corpus.read_text(encoding="utf-8"))
    active = [p for p in rows if p.get("active", True) and p.get("available", 1) != 0]
    groups = [p[0] for p in INTENTS]
    # 同一商品的名称、改写、价格题始终同组。分组只是预留开发与验证用途，
    # 并不代表这些助手编写的问题属于独立人类测试集。
    dev_groups = set(random.Random(20261116).sample(groups, 6))
    cases = []
    for number, (pid, paraphrase) in enumerate(INTENTS, 1):
        source = next(p for p in active if p["productId"] == pid)
        # 同品牌同完整标题的重复目录记录一并判为相关，避免漏标同款。
        relevant = [p for p in active if (p["brand"], p["title"]) == (source["brand"], source["title"])]
        split = "dev" if pid in dev_groups else "test"
        named = f'{source["brand"]} {source["title"]}'
        prices = sorted({p["priceCents"] for p in relevant})
        ceiling = prices[(len(prices) - 1) // 2]
        variants = [
            ("name", named, "ALL", {}),
            ("paraphrase", paraphrase, "ALL", {}),
            ("price_filter", f"{paraphrase}，最多{ceiling / 100:g}港元", source["category"],
             {"maxPriceCents": ceiling}),
        ]
        for family, query, category, filters in variants:
            gold = [p["skuId"] for p in relevant
                    if not filters or p["priceCents"] <= ceiling]
            cases.append(dict(id=f"P{number:02d}-{family}", group=pid, split=split,
                              family=family, query=query, category=category, filters=filters,
                              gold=sorted(gold), label_basis={"brand": source["brand"],
                                  "title": source["title"], "kind": "same_brand_and_full_title"}))
    for number, (group, query, types) in enumerate(PURPOSES, 1):
        gold = sorted(p["skuId"] for p in active if p["productType"] in types)
        if not gold:
            raise ValueError(f"用途题没有目录答案：{group}")
        cases.append(dict(id=f"U{number:02d}", group=group, split="dev" if number <= 2 else "test",
                          family="purpose", query=query, category="ALL", filters={}, gold=gold,
                          label_basis={"kind": "product_types", "types": types}))
    negatives = [
        ("苹果 iPhone 16 Pro 256GB 手机", {}, "ALL", "目录无手机"),
        ("家用全自动滚筒洗衣机", {}, "ALL", "目录只有洗衣用品，没有洗衣机"),
        ("智能电饭煲", {}, "ALL", "目录无电饭煲"),
        ("足金项链 20克", {}, "ALL", "目录无首饰"),
        ("牛奶", {"maxPriceCents": 0}, "ALL", "没有零价商品"),
        ("面包", {"material": "玻璃"}, "ALL", "目录没有材质标注为玻璃的商品"),
    ]
    for number, (query, filters, category, reason) in enumerate(negatives, 1):
        cases.append(dict(id=f"N{number:02d}", group=f"negative-{number}", split="control",
                          family="empty_filter" if filters else "out_of_catalog", query=query,
                          category=category, filters=filters, gold=[], label_basis={"reason": reason}))
    # 精确 SKU 直达绕过排名，不能算作混合检索带来的收益。
    for number, pid in enumerate(groups[:3], 1):
        sku = next(p["skuId"] for p in active if p["productId"] == pid)
        cases.append(dict(id=f"X{number:02d}", group=pid, split="control", family="exact_sku",
                          query=sku, category="ALL", filters={}, gold=[sku], label_basis={"kind": "exact"}))
    sku = cases[-1]["query"]
    for number, query, category, filters, error in [
        (4, "SKU-NOT-IN-FROZEN-CATALOG", "ALL", {}, "PRODUCT_UNAVAILABLE"),
        (5, sku, "ALL", {"maxPriceCents": 0}, None),
        (6, sku, "不存在的商品类别", {}, None),
    ]:
        cases.append(dict(id=f"X{number:02d}", group=f"exact-{number}", split="control",
                          family="exact_sku", query=query, category=category, filters=filters,
                          gold=[], expected_error=error, label_basis={"kind": "exact_constraint"}))
    destination.mkdir(parents=True)
    write_json(destination / "cases.json", cases)
    write_json(destination / "manifest.json", {
        "version": "v1", "created_at": datetime.now(timezone.utc).isoformat(),
        "label_author": "coding_assistant", "independent_human_review": False,
        "corpus": str(corpus.relative_to(ROOT)).replace("\\", "/"),
        "corpus_sha256": digest(corpus), "cases_sha256": digest(destination / "cases.json"),
        "builder_sha256": digest(__file__), "corpus_rows": len(rows), "eligible_rows": len(active),
        "case_count": len(cases), "families": dict(Counter(c["family"] for c in cases)),
        "splits": dict(Counter(c["split"] for c in cases)),
        "protocol": {"k": 5, "candidate_limit": 32, "rrf_k": 60, "weights": [1, 1],
                     "vector_floor": 0.45, "repetitions": 3, "seed": 20261116,
                     "primary_metric": "ndcg_at_5", "secondary": ["recall_at_5", "hit_at_5", "mrr_at_5"],
                     "tuning_performed": False},
    })
    # 标签审核页提供完整金标与原始目录事实，方便用户逐题核对而不是只看一个总分。
    by_sku = {p["skuId"]: p for p in active}
    lines = ["# 商品检索题目及标签审核", "", "标签由编码助手编写，未独立人工验收。运行排名前生成。", ""]
    for case in cases:
        lines += [f'## {case["id"]} · {case["split"]}', "", case["query"], "",
                  f'类别：{case["category"]}；过滤：{json.dumps(case["filters"], ensure_ascii=False)}',
                  f'标注依据：{json.dumps(case["label_basis"], ensure_ascii=False)}',
                  f'相关 SKU 数：{len(case["gold"])}', ""]
        for sku in case["gold"]:
            p = by_sku[sku]
            lines.append(f'- {sku}：{p["brand"]} {p["title"]} · {p["merchant"]} · {p["priceCents"] / 100:g} 港元')
        lines.append("")
    (destination / "标签审核.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"fixture": str(destination), "cases": len(cases)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "eval/product-retrieval/v1")
    freeze(parser.parse_args().output)
