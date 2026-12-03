"""先冻结精确区分题，再独立运行三路对照；不修改生产代码或旧题集。"""
import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import uuid

from app.commerce.catalog.documents import load_documents
from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from scripts.eval_bm25_threshold import production_hashes
from scripts.eval_natural_retrieval import evaluate, aggregate
from scripts.eval_product_retrieval import copy_product_index, digest, write_json
from scripts.verify_product_filters import seed_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval/product-retrieval/exact-v1"
CORPUS = ROOT / "eval/agent-scenarios/v1/products.json"


def definitions():
    """按目录中的真实差异构造题目，不读取任何检索成绩。"""
    cases = []
    def add(family, query, brand, types, title=None):
        cases.append({"id": f'{family[0].upper()}{1 + sum(c["family"] == family for c in cases):02}',
                      "family": family, "query": query,
                      "selector": {"brand": brand, "types": types, "title": title}})
    for brand in ("金霸王", "劲量", "超霸"):
        for model in ("AA", "AAA"):
            add("model", f"找{brand}的{model}电池，包装粒数不限", brand, [f"{model} 电池"])
    for model, title in (("SS", "声波震动牙刷 - 超细刷头 (SS) 1支"), ("M", "声波震动牙刷 - 标准刷头 (M) 1支")):
        add("model", f"我要适齿美声波震动牙刷，刷头型号{model}", "适齿美", ["电动牙刷 (乾电池式)"], title)
    for size in ("236", "946"):
        add("spec", f"维记鲜牛奶，{size}毫升装", "维记", ["低温冷藏鲜奶/牛奶饮品"], f"鲜牛奶 {size}毫升")
    for size in ("236", "946"):
        add("spec", f"百福高钙低糖鲜豆浆，{size}毫升装", "百福", ["冷藏鲜豆浆"], f"鲜豆浆 - 高钙低糖 {size}毫升")
    for size, title in (("200", "醇品即溶咖啡 200克"), ("500", "醇品即溶咖啡 - 罐装 500克")):
        add("spec", f"雀巢咖啡醇品即溶咖啡，{size}克装", "雀巢咖啡", ["即溶咖啡"], title)
    for size in ("125", "908"):
        add("spec", f"丹麦蓝罐牛油曲奇，{size}克装", "丹麦蓝罐", ["曲奇"], f"牛油曲奇 {size}克")
    for brand in ("安佳", "大公司", "银宝", "总统牌"):
        add("brand", f"只看{brand}牌的牛油，有盐无盐都可以，大小不限", brand, ["牛油"])
    for brand in ("斧头牌", "超值牌", "Ecostore", "滴洁"):
        add("brand", f"洗洁精只看{brand}这个品牌，香味和包装不限", brand, ["洗洁精"])
    return cases


def freeze():
    assert not FIXTURE.exists(), "不覆盖冻结题目；修改须新建版本"
    documents = load_documents(CORPUS)
    styles = {d.row["productId"]: d.row for d in documents}
    cases = definitions()
    for case in cases:
        s = case["selector"]
        def matches(row):
            return row["brand"] == s["brand"] and row["productType"] in s["types"] and (s["title"] is None or row["title"] == s["title"])
        gold = sorted(pid for pid, row in styles.items() if matches(row))
        if case["family"] == "model" and s["types"][0] in ("AA 电池", "AAA 电池"):
            pool = [pid for pid, r in styles.items() if r["brand"] == s["brand"] and r["productType"] in ("AA 电池", "AAA 电池")]
        else:
            pool = [pid for pid, r in styles.items() if r["productType"] in s["types"] and
                    (case["family"] == "brand" or r["brand"] == s["brand"])]
        distractors = sorted(set(pool) - set(gold))
        assert gold and distractors, case["id"]
        case.update(gold=gold, gold_skus=sorted(d.product_id for d in documents if matches(d.row)),
                    distractors=distractors, split="diagnostic", category="ALL", filters={}, product_type="")
    assert Counter(c["family"] for c in cases) == {"model": 8, "spec": 8, "brand": 8}
    FIXTURE.mkdir(parents=True)
    write_json(FIXTURE / "cases.json", cases)
    write_json(FIXTURE / "manifest.json", {
        "created_at": datetime.now(timezone.utc).isoformat(), "corpus": CORPUS.relative_to(ROOT).as_posix(),
        "corpus_sha256": digest(CORPUS), "cases_sha256": digest(FIXTURE / "cases.json"),
        "script_sha256": digest(Path(__file__)), "production_sources": production_hashes(),
        "count": 24, "families": {"model": 8, "spec": 8, "brand": 8},
        "scope": "精确区分专项诊断；非随机线上分布，不与旧题拼接计算总体提升",
        "labels": "助手按目录品牌、类型、标题枚举，未独立人工复核；允许与旧题共享商品",
        "protocol": {"modes": ["bm25", "vector", "hybrid_1.5"], "bm25_min_score": 0,
                     "vector_min_score": .45, "weights": [1., 1.5], "rrf_k": 60,
                     "candidates_per_branch": 32, "fused_limit": 32, "unit": "productId dedup, first occurrence",
                     "primary": "ndcg_at_5", "secondary": ["hit_at_1", "hit_at_5", "recall_at_5"],
                     "filters": "none; all explicit brand/model/spec words remain in query",
                     "tuning": "none; retain all cases and failures"}})
    lines = ["# 品牌、型号、规格精确区分题（24道）", "", "运行检索前冻结；每组8题。答案按商品款式计，所有商户SKU都有效。",
             "只按用户明确条件判相关；例如未指定包装粒数，则同品牌同型号的各种粒数都算正确。",
             "标注由助手根据目录完成，尚未独立人工复核；本题组用于专项诊断。", ""]
    for c in cases:
        lines += [f'## {c["id"]} · {c["family"]}', "", c["query"], "", "正确答案："]
        lines += [f'- {pid}：{styles[pid]["brand"]} {styles[pid]["title"]}' for pid in c["gold"]]
        lines += ["", "目录中已有的易混淆商品（示例，不是检索结果）："]
        lines += [f'- {pid}：{styles[pid]["brand"]} {styles[pid]["title"]}' for pid in c["distractors"][:6]]
        lines += [""]
    (FIXTURE / "题目与答案.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"frozen": len(cases), "gold_counts": {c["id"]: len(c["gold"]) for c in cases},
                      "cases_sha256": digest(FIXTURE / "cases.json")}, ensure_ascii=False))


def summarize(rows):
    result = aggregate(rows)
    result.update({key: sum(r[key] for r in rows) / len(rows) for key in ("hit_at_1", "recall_at_5")})
    return result


async def run(output):
    output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["cases_sha256"] == digest(FIXTURE / "cases.json")
    assert manifest["corpus_sha256"] == digest(CORPUS)
    assert manifest["script_sha256"] == digest(Path(__file__))
    before = production_hashes()
    assert before == manifest["production_sources"]
    cases = json.loads((FIXTURE / "cases.json").read_text(encoding="utf-8"))
    write_json(output / "protocol.json", manifest)
    settings = Config.load()
    assert settings.qdrant_url, "需运行独立Qdrant服务"
    with tempfile.TemporaryDirectory(prefix="qiwu-exact-") as temporary:
        config = replace(settings, data_dir=Path(temporary), product_catalog=CORPUS,
                         local_embedding_dir=settings.local_embedding_dir or settings.data_dir / "models/bge-small-zh-v1.5",
                         product_vector_weight=1.5, qdrant_prefix="exact_" + uuid.uuid4().hex[:12],
                         reranker_url="", reranker_model="")
        copy_product_index(settings.data_dir, config.data_dir)
        local = ProductSearch(replace(config, qdrant_url="", qdrant_prefix="shop"))
        server = ProductSearch(config)
        try:
            await local.start()
            assert local.vector.mode == "hybrid", local.vector.degraded_reason
            await seed_server(local, server)
            await server.start()
            assert server.vector.mode == "hybrid" and server.vector.local is not None
            rows = await evaluate(server, cases, [1.5], output)
            golds = {c["id"]: set(c["gold"]) for c in cases}
            for row in rows:
                ids = [p["productId"] for p in row["returned"]]
                gold = golds[row["id"]]
                row["hit_at_1"] = int(bool(ids) and ids[0] in gold)
                row["recall_at_5"] = len(set(ids) & gold) / len(gold)
            modes = manifest["protocol"]["modes"]
            metrics = {m: summarize([r for r in rows if r["mode"] == m]) for m in modes}
            families = {f: {m: summarize([r for r in rows if r["mode"] == m and r["family"] == f]) for m in modes}
                        for f in manifest["families"]}
            assert production_hashes() == before
            assert digest(FIXTURE / "cases.json") == manifest["cases_sha256"]
            report = {"manifest": manifest, "metrics": metrics, "families": families, "rows": rows,
                      "production_unchanged": True, "model_key": server.vector._embedding_key()}
            write_json(output / "report.json", report)
            lines = ["# 精确区分专项对比", "", "24道题先冻结再运行，真实BM25/BGE/Qdrant。未改生产，未调权重，未加BM25门槛。",
                     "每路32条SKU，评测按款式去重取前五；没有预先把答案的品牌/型号/规格做成过滤条件。", "",
                     "| 方法 | nDCG@5 | 首条命中率 | 前五命中率 | Recall@5 |", "|---|---:|---:|---:|---:|"]
            for mode, m in metrics.items():
                lines.append(f'| {mode} | {m["ndcg_at_5"]:.4f} | {m["hit_at_1"]:.2%} | {m["hit_at_5"]:.2%} | {m["recall_at_5"]:.2%} |')
            lines += ["", "## 分组 nDCG@5", "", "| 类别 | BM25 | 向量 | 混合 |", "|---|---:|---:|---:|"]
            for family, ms in families.items():
                lines.append(f'| {family} | ' + ' | '.join(f'{ms[m]["ndcg_at_5"]:.4f}' for m in modes) + ' |')
            lines += ["", "## 逐题对比", "", "| 题号 | 查询 | BM25 nDCG | 向量 nDCG | 混合 nDCG |", "|---|---|---:|---:|---:|"]
            for c in cases:
                scores = {r["mode"]: r["scores"]["ndcg_at_5"] for r in rows if r["id"] == c["id"]}
                lines.append(f'| {c["id"]} | {c["query"]} | ' + ' | '.join(f'{scores[m]:.4f}' for m in modes) + ' |')
            lines += ["", "题目与标签为助手按目录构造，未人工独立复核；同一产品族的题相关联，不能视作24个独立随机样本。",
                      "这是精确区分专项，不代表线上分布，也不与旧自然语言题拼接制造总体涨幅。未进行统计显著性结论。",
                      "不经过聊天模型提取条件，本次检验检索器本身；结果不能直接等同于端到端Agent成功率。",
                      "全部保留失败，生产源码前后指纹一致；混合候选逐SKU与生产调用核对一致。"]
            (output / "结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(json.dumps({"metrics": metrics, "families": families}, ensure_ascii=False), flush=True)
        finally:
            if server.vector.vector:
                name = f"{config.qdrant_prefix}_products_{server.vector._embedding_key()}"
                if await server.vector.vector.collection_exists(name):
                    await server.vector.vector.delete_collection(name)
            await server.close()
            await local.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("freeze", "run"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.stage == "freeze":
        freeze()
    else:
        if args.output is None:
            parser.error("run requires --output")
        asyncio.run(run(args.output.resolve()))
