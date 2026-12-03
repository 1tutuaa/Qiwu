"""在看检索结果前冻结 40 道商品自然语言题及按商品款式计分的标签。"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 三类题都有保留；明确商品题直接使用目录的真实品牌、标题和规格。
NAMED_PRODUCTS = [
    "P000000790", "P000002796", "P000001933", "P000003032", "P000000965",
    "P000002319", "P000000068", "P000003123", "P000003105", "P000003011",
]
PARAPHRASES = [
    ("没开封可以常温存放的牛奶或奶类饮品", ["UHT常温保鲜牛奶/牛奶饮品"], []),
    ("想找冲着喝、不额外加蔗糖的豆浆粉", ["即冲豆浆"], ["无蔗糖添加"]),
    ("想买奶酪，切片、碎的或者整块都行", ["片装芝士 / 碎芝士 / 硬芝士"], []),
    ("帮我找花生做的抹面包酱", ["花生酱"], []),
    ("吐司上抹的水果甜酱", ["果酱"], []),
    ("买些刷牙后含漱清洁口腔的液体", ["漱口水"], []),
    ("我需要清理牙缝的那种细线", ["牙线"], []),
    ("洗完头再用的润发乳", ["护发素 / 润发乳"], []),
    ("用于脸部日常清洁的洗面奶", ["洗面膏 / 潔面乳 / 潔面啫喱"], []),
    ("有没有洗衣服用的凝珠，一颗一颗那种", ["洗衣珠 / 洗衣胶囊"], []),
    ("想买卷起来的厕所用纸", ["卫生纸 / 厕纸"], []),
    ("有没有七号电池", ["AAA 电池"], []),
    ("想买给猫吃的罐头或者袋装湿粮", ["罐装猫粮 / 湿猫粮"], []),
    ("看看给狗吃的袋装干粮", ["乾狗粮"], []),
    ("有没有给猫上厕所用的猫砂", ["猫沙"], []),
]
PURPOSES = [
    ("厨房水槽下水不通，找专门疏通管道的清洁剂", ["渠道清洁剂"]),
    ("衣柜里潮潮的，想放不用插电的吸湿用品", ["吸湿器 / 吸湿剂 - 盒装", "吸湿器 / 吸湿剂 - 袋装"]),
    ("想给剩饭碗口盖一层透明薄膜，放冰箱时用", ["保鲜纸"]),
    ("烤箱烤东西，想买能包住食物的铝箔", ['"锡纸" (铝箔)']),
    ("打扫卫生时想戴清洁手套，隔开洗洁精和脏水", ["手套"]),
    ("想把窗户玻璃擦干净，找专门的清洁液", ["玻璃清洁剂"]),
    ("灶台上油腻腻的，想买厨房专用清洁剂", ["厨房清洁剂"]),
    ("洗澡间想做一次清洁，有专门用的清洁液吗", ["浴室清洁剂"]),
    ("卫生间马桶里面的污渍，想买专用清洁剂", ["洁厕剂"]),
    ("想让洗完的衣服软一点，找洗涤之后用的护理剂", ["柔顺剂"]),
    ("衣服局部有顽固污渍，想买专门去渍的用品", ["去渍剂"]),
    ("刚洗好脸，想找脸上用的保湿霜或保湿凝露", ["面部保濕霜/保濕凝露/保濕凝膠/保濕啫喱"]),
    ("想买涂身体皮肤的保湿乳，洗澡后用的", ["身体润肤露/润肤乳霜"]),
    ("外出时没水洗手，想带一瓶酒精免洗清洁液", ["酒精搓手液"]),
    ("饭后擦嘴，想买放桌上抽取的纸巾", ["盒装面纸", "软抽面纸"]),
]
# 提前固定 10 个开发意图。其余 30 个只在锁定权重后评分。
# 唯一可能共享款式的 N06（指定盒装纸）与 U15（抽取纸）都留在 test。
DEV_IDS = {"N02", "N05", "N08", "C03", "C06", "C13", "U02", "U06", "U10", "U14"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    output = ROOT / "eval/product-retrieval/natural-v1"
    if output.exists():
        raise ValueError("不覆盖冻结题集；如需修改应创建新版本")
    corpus = ROOT / "eval/agent-scenarios/v1/products.json"
    products = json.loads(corpus.read_text(encoding="utf-8"))
    products = [p for p in products if p.get("active", True) and p.get("available", 1) != 0]
    cases = []
    for number, pid in enumerate(NAMED_PRODUCTS, 1):
        p = next(p for p in products if p["productId"] == pid)
        cases.append({"id": f"N{number:02d}", "family": "named",
                      "query": f'{p["brand"]} {p["title"]}',
                      "selector": {"brand": p["brand"], "title": p["title"]}})
    for number, (query, types, words) in enumerate(PARAPHRASES, 1):
        cases.append({"id": f"C{number:02d}", "family": "paraphrase", "query": query,
                      "selector": {"types": types, "title_contains_all": words}})
    for number, (query, types) in enumerate(PURPOSES, 1):
        cases.append({"id": f"U{number:02d}", "family": "purpose", "query": query,
                      "selector": {"types": types}})
    for case in cases:
        selector = case["selector"]
        relevant = [p for p in products
                    if ("types" not in selector or p["productType"] in selector["types"])
                    and ("brand" not in selector or p["brand"] == selector["brand"])
                    and ("title" not in selector or p["title"] == selector["title"])
                    and all(w in p["title"] for w in selector.get("title_contains_all", []))]
        case.update(split="dev" if case["id"] in DEV_IDS else "test", category="ALL", filters={},
                    gold=sorted({p["productId"] for p in relevant}),
                    gold_skus=sorted(p["skuId"] for p in relevant),
                    product_type=None)
        assert case["gold"], case["id"]
    dev_styles = {pid for c in cases if c["split"] == "dev" for pid in c["gold"]}
    test_styles = {pid for c in cases if c["split"] == "test" for pid in c["gold"]}
    assert not dev_styles & test_styles, "开发和验证的相关商品款式重叠"
    assert Counter(c["split"] for c in cases) == {"dev": 10, "test": 30}
    output.mkdir(parents=True)
    save(output / "cases.json", cases)
    save(output / "manifest.json", {
        "version": "natural-v1", "created_at": datetime.now(timezone.utc).isoformat(),
        "corpus": corpus.relative_to(ROOT).as_posix(), "corpus_sha256": sha(corpus),
        "cases_sha256": sha(output / "cases.json"), "builder_sha256": sha(Path(__file__)),
        "author": "coding_assistant", "independent_human_review": False,
        "scope": "人工构造的商品自然语言检索场景；不是线上用户分布或旧80题的新版成绩",
        "families": dict(Counter(c["family"] for c in cases)),
        "splits": dict(Counter(c["split"] for c in cases)),
        "dev_test_relevant_styles_overlap": False,
        "protocol": {
            "unit": "productId; keep first ranked merchant occurrence, then top 5",
            "k": 5, "candidate_limit_per_branch_sku": 32, "rrf_k": 60,
            "vector_score_floor": 0.45, "primary_metric": "ndcg_at_5",
            "secondary_metrics": ["precision_at_5", "hit_at_5"],
            "precision_denominator": 5,
            "bm25_weight": 1.0, "vector_weight_candidates": [1.0, 0.5, 0.75, 1.5, 2.0],
            "selection": "dev mean nDCG@5; ties prefer equal weights then closest to 1",
            "test": "score once after selection is written; keep every query",
        }})
    by_pid = {p["productId"]: p for p in products}
    lines = ["# 40道商品自然语言检索题", "",
             "名称10题、口语改写15题、用途15题；开发10题，验证30题。运行检索前冻结。",
             "标签由编码助手根据目录编写，尚未独立人工复核；按商品款式去重计分。", ""]
    for case in cases:
        lines += [f'## {case["id"]} · {case["family"]} · {case["split"]}', "",
                  case["query"], "", f'相关款式数：{len(case["gold"])}；依据：{json.dumps(case["selector"], ensure_ascii=False)}', ""]
        lines += [f'- {pid}：{by_pid[pid]["brand"]} {by_pid[pid]["title"]}' for pid in case["gold"]]
        lines.append("")
    (output / "题目与答案.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"cases": len(cases), "dev": 10, "test": 30, "directory": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
