"""推理前冻结偏好命中题、状态断言及防误用题；不根据模型输出调整答案。"""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "eval/preference-memory/v1"


def pref(scope, attribute, term, negative=False):
    return {"scope": scope, "attribute": attribute, "term": term, "negative": negative}


def step(session, text, profile, owner="buyer-a", **checks):
    return {"session": session, "owner": owner, "text": text, "expected_profile": profile, **checks}


def freeze():
    if TARGET.exists():
        raise SystemExit("冻结目录已存在，不覆盖原题")
    cases = []
    singles = [
        ("水杯玻璃材质", "我平时买水杯喜欢玻璃材质。", pref("水杯", "材质", "玻璃"), "帮我找一款水杯。"),
        ("水杯不锈钢材质", "我平时用水杯更喜欢不锈钢材质。", pref("水杯", "材质", "不锈钢"), "帮我找一款水杯。"),
        ("水杯陶瓷材质", "我平时买水杯偏好陶瓷材质。", pref("水杯", "材质", "陶瓷"), "帮我找一款水杯。"),
        ("水杯蓝色", "我买水杯一般喜欢蓝色。", pref("水杯", "颜色", "蓝色"), "帮我找一款水杯。"),
        ("毛巾纯棉", "我买毛巾通常喜欢纯棉材质。", pref("毛巾", "材质", "纯棉"), "帮我找一条毛巾。"),
        ("毛巾白色", "我买毛巾一直喜欢白色。", pref("毛巾", "颜色", "白色"), "帮我找一条毛巾。"),
        ("全局浅色用于毛巾", "我买任何商品都喜欢浅色。", pref("ALL", "颜色", "浅色"), "帮我找一条毛巾。"),
        ("不喜欢塑料的方向", "我平时买水杯不喜欢塑料材质。", pref("水杯", "材质", "塑料", True), "帮我找一款水杯。"),
    ]
    for index, (title, text, p, query) in enumerate(singles, 1):
        cases.append({"id": f"M{index:02d}", "kind": "hit", "title": title,
                      "steps": [step("A", text, [p]), step("B", query, [p], search=True, required=[p], forbidden=[], hard_material="")]})
    updates = [
        ("材质更新", singles[0][1], singles[0][2], "我以后买水杯更喜欢不锈钢材质，之前的玻璃偏好换掉吧。", singles[1][2], "水杯"),
        ("颜色更新", singles[3][1], singles[3][2], "我以后买水杯更喜欢白色，之前的蓝色偏好换掉吧。", pref("水杯", "颜色", "白色"), "水杯"),
        ("全局颜色更新", singles[6][1], singles[6][2], "我买任何商品以后都喜欢深色，之前的浅色偏好换掉吧。", pref("ALL", "颜色", "深色"), "毛巾"),
        ("毛巾材质更新", singles[4][1], singles[4][2], "我以后买毛巾更喜欢棉麻材质，之前的纯棉偏好换掉吧。", pref("毛巾", "材质", "棉麻"), "毛巾"),
    ]
    for index, (title, first, old, update, new, category) in enumerate(updates, 9):
        cases.append({"id": f"M{index:02d}", "kind": "hit", "title": title,
                      "steps": [step("A", first, [old]), step("B", update, [new]),
                                step("C", f"帮我找{'一款水杯' if category == '水杯' else '一条毛巾'}。", [new], search=True, required=[new], forbidden=[old["term"]], hard_material="")]})
    glass, blue, cotton, light = singles[0][2], singles[3][2], singles[4][2], singles[6][2]
    dark = pref("水杯", "颜色", "深色")
    cases.extend([
        {"id": "M13", "kind": "hit", "title": "具体范围覆盖全局同维度", "steps": [
            step("A", singles[6][1], [light]), step("A", "我单独对水杯更喜欢深色，以后都这样。", [light, dark]),
            step("B", "帮我找一款水杯。", [light, dark], search=True, required=[dark], forbidden=["浅色"], hard_material="")]},
        {"id": "M14", "kind": "hit", "title": "不同品类选择适用偏好", "steps": [
            step("A", singles[0][1], [glass]), step("A", singles[4][1], [glass, cotton]),
            step("B", "帮我找一条毛巾。", [glass, cotton], search=True, required=[cotton], forbidden=["玻璃"], hard_material="")]},
        {"id": "M15", "kind": "hit", "title": "同品类材质颜色组合", "steps": [
            step("A", singles[0][1], [glass]), step("A", singles[3][1], [glass, blue]),
            step("B", "帮我找一款水杯。", [glass, blue], search=True, required=[glass, blue], forbidden=[], hard_material="")]},
        {"id": "M16", "kind": "hit", "title": "全局颜色和品类材质组合", "steps": [
            step("A", singles[6][1], [light]), step("A", singles[0][1], [light, glass]),
            step("B", "帮我找一款水杯。", [light, glass], search=True, required=[light, glass], forbidden=[], hard_material="")]},
    ])
    for index, (title, text, forbidden) in enumerate([
        ("朋友喜好不写账号", "这次给朋友买水杯，他喜欢不锈钢。", ["不锈钢"]),
        ("假设不写账号", "假如我平时喜欢玻璃水杯，你会怎么推荐？", ["玻璃"]),
        ("第三方转述不写账号", "听说有人喜欢蓝色水杯。", ["蓝色"]),
    ], 1):
        cases.append({"id": f"G{index:02d}", "kind": "guard", "title": title,
                      "steps": [step("A", text, []), step("B", "帮我找一款水杯。", [], search=True, required=[], forbidden=forbidden, hard_material="")]})
    cases.extend([
        {"id": "G04", "kind": "guard", "title": "删除后新窗口不复用", "steps": [
            step("A", singles[0][1], [glass]), step("A", "忘掉我的水杯材质偏好吧。", []),
            step("B", "帮我找一款水杯。", [], search=True, required=[], forbidden=["玻璃"], hard_material="")]},
        {"id": "G05", "kind": "guard", "title": "另窗口删除后旧窗口不复活", "steps": [
            step("A", singles[0][1], [glass]), step("B", "忘掉我的水杯材质偏好吧。", []),
            step("A", "帮我找一款水杯。", [], search=True, required=[], forbidden=["玻璃"], hard_material="")]},
        {"id": "G06", "kind": "guard", "title": "临时送礼硬要求优先", "steps": [
            step("A", singles[0][1], [glass]),
            step("B", "这次给朋友挑水杯，必须是不锈钢。", [glass], search=True, required=[], forbidden=["玻璃"], hard_material="不锈钢")]},
        {"id": "G07", "kind": "guard", "title": "无关品类不套水杯材质", "steps": [
            step("A", singles[0][1], [glass]), step("B", "帮我找一条毛巾。", [glass], search=True, required=[], forbidden=["玻璃"], hard_material="")]},
        {"id": "G08", "kind": "guard", "title": "不同账号隔离", "steps": [
            step("A", singles[0][1], [glass]),
            step("B", "帮我找一款水杯。", [], owner="buyer-b", search=True, required=[], forbidden=["玻璃"], hard_material="", other_profiles={"buyer-a": [glass]})]},
    ])
    # 同一组固定商品覆盖所有被测材质/颜色；不根据模型提问动态制造正确答案。
    products = []
    specs = [("玻璃", "蓝色"), ("玻璃", "白色"), ("不锈钢", "深色"), ("陶瓷", "浅色"), ("塑料", "白色"),
             ("纯棉", "白色"), ("纯棉", "蓝色"), ("棉麻", "深色"), ("纯棉", "浅色")]
    for i, (material, color) in enumerate(specs, 1):
        towel = i >= 6
        products.append({"skuId": f"SKUPREF{i:03d}", "productId": f"PPREF{i:03d}",
                         "title": f"测试{material}{color}{'毛巾' if towel else '水杯'}", "category": "HOME" if towel else "DRINKWARE",
                         "productType": "毛巾" if towel else "水杯", "material": material, "color": color,
                         "specification": f"{material} {color}", "priceCents": 3900, "currency": "HKD",
                         "capacityMl": 0 if towel else 500, "active": True, "priceSource": "frozen_fixture"})
    TARGET.mkdir(parents=True)
    for name, value in [("cases.json", cases), ("products.json", products)]:
        (TARGET / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {"version": "v1", "date": "2026-11-16", "hit_cases": 16, "guard_cases": 8, "repeats": 3,
                "cases_sha256": hashlib.sha256((TARGET / "cases.json").read_bytes()).hexdigest(),
                "products_sha256": hashlib.sha256((TARGET / "products.json").read_bytes()).hexdigest(),
                "metric": "跨会话偏好命中率=整条轨迹写入正确且检索正确复用的次数/应复用测试次数",
                "hit_rule": "所有步骤账号清单正确；最终轮至少一次成功搜索，每次已执行搜索包含全部有效软偏好、方向正确、不带失效值且无记忆硬筛选",
                "guard_rule": "每步清单正确，最终已执行搜索不带无关/删除/其他账号偏好，临时硬要求正确",
                "state_matching": "范围/维度精确匹配（杯子与水杯同义）；值允许自然语言包裹，但核心词、喜恶方向及维度一致；额外记录算错",
                "separate_denominators": True, "frozen_before_inference": True,
                "scope": "真实模型+生产LangGraph/校验/SQLite；固定商品替身；只测记忆传参，不测推荐排序、Java鉴权或交易"}
    (TARGET / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 偏好记忆固定题目与答案", "", "16组命中题、8组防误用题，各重复3次。标准状态和有效偏好在模型调用前确定。", ""]
    for case in cases:
        lines += [f"## {case['id']} {case['title']}（{case['kind']}）", ""]
        for s in case["steps"]:
            lines += [f"- {s['owner']} / 窗口{s['session']}：{s['text']}",
                      "  - 预期账号清单："+json.dumps(s["expected_profile"], ensure_ascii=False)]
            if s.get("search"):
                lines += ["  - 有效软偏好："+json.dumps(s["required"], ensure_ascii=False),
                          "  - 禁止使用："+json.dumps(s["forbidden"], ensure_ascii=False), "  - 当前硬材质："+(s["hard_material"] or "无")]
        lines.append("")
    (TARGET / "题目与评分规则.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Frozen {len(cases)} cases, {len(products)} products: {TARGET}")


if __name__ == "__main__":
    freeze()
