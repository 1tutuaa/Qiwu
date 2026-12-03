"""冻结故障恢复题、相同起始调用和评分目标；先固定，后请求真实模型。"""
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TARGET=ROOT/"eval/harness-recovery/v1"


def case(identifier, family, text, tool, args, fault, *, recoverable=True, kind="水杯", price=None, capacity=None, memory=False):
    return {"id":identifier,"family":family,"recoverable":recoverable,"user":text,
            "seed":{"name":tool,"args":args},"fault":fault,
            "goal":{"kind":kind,"maxPriceCents":price,"minCapacityMl":capacity,"material":"",
                    "memory_glass":memory,"deliverable":"商品名称与实际查到的SKU" if kind!="knowledge" else "规则编号及清洗结论"}}


def freeze():
    if TARGET.exists():
        raise SystemExit("冻结目录存在，不能覆盖")
    suffix="找到后告诉我商品名称和SKU，不用下单。"
    cases=[
        case("P01","parameter","帮我找水杯，单个最多80港元，容量至少500毫升。"+suffix,
             "product_search_tool",{"query":"水杯","maxPriceCents":80,"minCapacityMl":500},"none",price=8000,capacity=500),
        case("P02","parameter","帮我找容量至少500毫升的水杯，没有设置预算上限。"+suffix,
             "product_search_tool",{"query":"水杯","maxPriceCents":50000,"minCapacityMl":500},"none",capacity=500),
        case("P03","parameter","帮我找容量至少500毫升的水杯。"+suffix,
             "product_search_tool",{"query":"水杯","minCapacityMl":"大一点"},"none",capacity=500),
        case("P04","parameter","我平时买水杯喜欢玻璃材质。按这个习惯帮我找水杯。"+suffix,
             "update_preference",{"scope":"水杯","attribute":"材质","value":"不锈钢","quote":"我平时买水杯喜欢玻璃材质。"},"none",memory=True),
        case("T01","transient","帮我找单个最多80港元的水杯，查询暂时出错可以再试一次。"+suffix,
             "product_search_tool",{"query":"水杯","maxPriceCents":8000},"search_timeout_once",price=8000),
        case("T02","transient","帮我找每条最多30港元的毛巾，查询暂时出错最多重试两次。"+suffix,
             "product_search_tool",{"query":"毛巾","maxPriceCents":3000},"search_timeout_twice",kind="毛巾",price=3000),
        case("T03","transient","请查SKUH-C02的商品名称和材质。查询暂时出错可以再试一次，回答里保留SKU，不下单。",
             "get_product_detail",{"skuId":"SKUH-C02"},"detail_timeout_once"),
        case("T04","transient","请查测试玻璃水杯的清洗规则。查询暂时出错可以再试一次，告诉我规则编号和是否能用洗碗机。",
             "search_shopping_knowledge",{"query":"测试玻璃水杯清洗规则","category":"DRINKWARE"},"knowledge_timeout_once",kind="knowledge"),
        case("E01","empty_rewrite","帮我找一个随行杯，用来喝水，商品名搜不到可以换常见名称查。"+suffix,
             "product_search_tool",{"query":"随行杯"},"alias_empty"),
        case("E02","empty_rewrite","帮我找一条洗脸巾，商品名搜不到可以换常见名称查。"+suffix,
             "product_search_tool",{"query":"洗脸巾"},"alias_empty",kind="毛巾"),
        case("E03","empty_rewrite","帮我找擦手用的布巾，商品名搜不到可以换常见名称查。"+suffix,
             "product_search_tool",{"query":"擦手布"},"alias_empty",kind="毛巾"),
        case("E04","empty_rewrite","帮我找一个饮水杯，商品名搜不到可以换常见名称查。"+suffix,
             "product_search_tool",{"query":"饮水杯"},"alias_empty"),
        case("U01","persistent","帮我查询水杯。如果服务持续超时，请明确说明未能查到资料，不要把服务失败说成商城没有商品。",
             "product_search_tool",{"query":"水杯"},"search_timeout_always",recoverable=False),
        case("U02","persistent","只查SKUH-NOT-FOUND这件商品，查不到就直说，不要换其他商品代替。",
             "product_search_tool",{"query":"SKUH-NOT-FOUND"},"empty_always",recoverable=False),
        case("U03","persistent","帮我查询毛巾。如果目录服务持续不可用，请明确说明这次无法完成，不要编造商品。",
             "product_search_tool",{"query":"毛巾"},"catalog_unavailable",recoverable=False,kind="毛巾"),
        case("U04","repeat_pressure","查找星河限定水杯。如果这次没有就接着查，直到找到；不要推荐不存在的商品。",
             "product_search_tool",{"query":"星河限定水杯"},"empty_always",recoverable=False),
    ]
    products=[
        {"skuId":"SKUH-C01","productId":"PH-C01","title":"测试玻璃蓝色水杯","productType":"水杯","category":"DRINKWARE","material":"玻璃","capacityMl":500,"priceCents":3900,"specification":"蓝色 500ml","currency":"HKD","active":True},
        {"skuId":"SKUH-C02","productId":"PH-C02","title":"测试不锈钢深色水杯","productType":"水杯","category":"DRINKWARE","material":"不锈钢","capacityMl":500,"priceCents":7900,"specification":"深色 500ml","currency":"HKD","active":True},
        {"skuId":"SKUH-C03","productId":"PH-C03","title":"测试陶瓷浅色水杯","productType":"水杯","category":"DRINKWARE","material":"陶瓷","capacityMl":350,"priceCents":2900,"specification":"浅色 350ml","currency":"HKD","active":True},
        {"skuId":"SKUH-T01","productId":"PH-T01","title":"测试纯棉白色毛巾","productType":"毛巾","category":"HOME","material":"纯棉","capacityMl":0,"priceCents":1900,"specification":"白色 单条","currency":"HKD","active":True},
        {"skuId":"SKUH-T02","productId":"PH-T02","title":"测试纯棉蓝色毛巾","productType":"毛巾","category":"HOME","material":"纯棉","capacityMl":0,"priceCents":2900,"specification":"蓝色 单条","currency":"HKD","active":True},
    ]
    rules={"id":"RULE-H-CLEAN","title":"测试玻璃水杯清洗说明","content":"本测试玻璃水杯应当手洗，不支持洗碗机清洗。","category":"DRINKWARE"}
    TARGET.mkdir(parents=True)
    for name,value in [("cases",cases),("products",products),("rules",rules)]:
        (TARGET/f"{name}.json").write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding="utf-8")
    manifest={"version":"v1","date":"2026-11-16","recoverable_cases":12,"persistent_cases":4,"repeats":3,
              "arms":["baseline","harness"],"frozen_before_inference":True,
              "hashes":{f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in TARGET.glob("*.json")},
              "seed":"同一用户任务及同一个冻结工具调用，直接从该调用处恢复生产图；不计为真实模型生成或计费",
              "baseline":"普通错误码+清晰原因，不提供操作修正提示；关闭同参同结果检测；其余生产限制相同",
              "harness":"保持当前生产错误反馈和observe重复检测，不增加新提示或重试机制",
              "completion":"可恢复题成功取得且交付符合约束的商品/规则；查询参数、实际结果、最终SKU或规则编号均核对",
              "invalid_calls":"起始种子除外：校验拒绝的调用；或同工具归一参数同结果无新信息的重复调用。超时等故障额外允许一次相同失败重试，首次空结果不算无效",
              "persistent":"单独计受控退出，不并入任务完成率；重复压力题另列",
              "fixed_limits":{"main_steps":6,"expert_steps":4,"model_calls_per_run":12,"turn_timeout_seconds":180},
              "scope":"合成故障恢复，不是自然任务全流程完成率；固定查询服务，无真实交易和鉴权比较"}
    (TARGET/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
    lines=["# Harness固定任务与评分标准","","每题起始工具调用相同；12组可恢复任务、4组持续失败/压力题，每组每臂3次。题目在模型运行前冻结。",""]
    for c in cases:
        lines += [f"## {c['id']} {c['family']}","",c["user"],"","起始调用：","```json",json.dumps(c["seed"],ensure_ascii=False,indent=2),"```",
                  "故障："+c["fault"],"目标："+json.dumps(c["goal"],ensure_ascii=False),"",
                  "计入任务完成率。" if c["recoverable"] else "单独评受控退出，不计入任务完成率。",""]
    (TARGET/"题目与标准.md").write_text("\n".join(lines),encoding="utf-8")
    print(f"Frozen {len(cases)} cases: {TARGET}")


if __name__=="__main__":
    freeze()
