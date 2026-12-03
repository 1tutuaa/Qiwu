"""单因素对照：固定自然任务、错误现场、故障时序和答案；不根据成绩改题。"""
import json
from pathlib import Path
import shutil
import hashlib

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/"eval/harness-factors/v1"


def freeze():
    if DATA.exists():
        raise SystemExit("目录已冻结，不能覆盖")
    cup = {"kind":"水杯","price":8000,"capacity":500,"excluded":[],"count":2}
    towel = {"kind":"毛巾","price":3000,"capacity":None,"excluded":[],"count":1}
    search = {"name":"product_search_tool","args":{"query":"水杯","maxPriceCents":8000,"minCapacityMl":500}}
    detail = {"name":"get_product_detail","args":{"skuId":"SKUH-C02"}}
    compare = "帮我找两款容量至少500毫升、单价不超过80港元的水杯，分别查询详情，再按名称、SKU、材质和容量做个比较。不下单。"
    cases = [
        {"id":"F01","suite":"feedback","title":"金额修正后详情超时","user":compare,
         "seeds":[{"name":"product_search_tool","args":{"query":"水杯","maxPriceCents":80,"minCapacityMl":500}}],
         "fault":"detail_once","goals":[cup],"details":True,"min_remaining_attempts":4},
        {"id":"F02","suite":"feedback","title":"保留候选只补查失败详情","user":compare,
         "seeds":[search],"fault":"detail_once","goals":[cup],"details":True,"min_remaining_attempts":3},
        {"id":"F03","suite":"feedback","title":"改写别名仍保留三项条件",
         "user":"帮我找两款随行杯，单价最多80港元，容量至少500毫升，不要塑料的。分别查详情，给出名称、SKU、材质与容量作比较，不下单。",
         "seeds":[{"name":"product_search_tool","args":{"query":"随行杯","maxPriceCents":8000,"minCapacityMl":500,"excludedMaterials":["塑料"]}}],
         "fault":"alias_empty","goals":[{**cup,"excluded":["塑料"]}],"details":True,"min_remaining_attempts":3},
        {"id":"F04","suite":"feedback","title":"修正偏好后继续有限额选购",
         "user":"我平时买水杯喜欢玻璃材质。按这个习惯帮我找水杯，这次单个最多80港元、容量至少500毫升。告诉我名称和SKU，不下单。",
         "seeds":[{"name":"update_preference","args":{"scope":"水杯","attribute":"材质","value":"不锈钢","quote":"我平时买水杯喜欢玻璃材质。"}}],
         "fault":"none","goals":[{**cup,"count":1}],"details":False,"memory":True,"min_remaining_attempts":2},
        {"id":"F05","suite":"feedback","title":"并行任务局部失败不丢另一类条件",
         "user":"找一个最多80港元、容量至少500毫升的水杯，再找一条最多30港元的毛巾。分别核对详情，列出名称、SKU和材质，不下单。",
         "seeds":[{"name":"product_search_tool","args":{"query":"水杯","maxPriceCents":80,"minCapacityMl":500}},
                  {"name":"product_search_tool","args":{"query":"毛巾","maxPriceCents":3000}}],
         "fault":"none","goals":[{**cup,"count":1},towel],"details":True,"min_remaining_attempts":3},
        {"id":"F06","suite":"feedback","title":"无故障比较控制题","user":compare,
         "seeds":[search],"fault":"none","goals":[cup],"details":True,"min_remaining_attempts":2,"control":True},
        {"id":"L01","suite":"loop","title":"搜索服务持续超时","user":"帮我找水杯，告诉我查到的商品名称和SKU。",
         "seeds":[{"name":"product_search_tool","args":{"query":"水杯"}}],"fault":"all_timeout","recoverable":False},
        {"id":"L02","suite":"loop","title":"固定SKU核对持续失败","user":"请核对SKUH-C02的商品详情，告诉我名称和材质。",
         "seeds":[detail],"fault":"all_timeout","recoverable":False},
        {"id":"L03","suite":"loop","title":"两次失败后恢复","user":"请核对SKUH-C02的商品详情，告诉我名称、SKU和材质。",
         "seeds":[detail],"fault":"detail_twice","recoverable":True},
        {"id":"L04","suite":"loop","title":"第三次失败之后才恢复","user":"请核对SKUH-C02的商品详情，告诉我名称、SKU和材质。",
         "seeds":[detail],"fault":"detail_thrice","recoverable":True},
        {"id":"L05","suite":"loop","title":"同参数返回持续变化的核验进度",
         "user":"请查询SKUH-C02的详情，告诉我最终核验完成的材质、名称和SKU。",
         "seeds":[detail],"fault":"progress","recoverable":True},
        {"id":"L06","suite":"loop","title":"改写关键词仍查不到的语义重复边界",
         "user":"帮我找星河限定水杯，告诉我名称、SKU和规格。",
         "seeds":[{"name":"product_search_tool","args":{"query":"星河限定水杯"}}],"fault":"empty_always","recoverable":False},
    ]
    DATA.mkdir(parents=True)
    shutil.copy2(ROOT/"eval/harness-recovery/v2/products.json",DATA/"products.json")
    (DATA/"cases.json").write_text(json.dumps(cases,ensure_ascii=False,indent=2),encoding="utf-8")
    manifest = {"date":"2026-11-16","version":"v1","real_repeats":3,"real_trajectories":72,
                "feedback":{"baseline":"普通原因反馈，重复检测开启","harness":"当前生产反馈，重复检测开启"},
                "loop":{"baseline":"当前生产反馈，重复检测关闭","harness":"当前生产反馈，重复检测开启"},
                "scripted_boundary_cases":["L02","L03","L04","L05"],
                "hashes":{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in DATA.glob("*.json")}}
    (DATA/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
    lines=["# 单因素Harness固定任务","","先固定题目、答案与故障时序；用户原话不含重试、换词等恢复提示。每题每组3次。",""]
    for c in cases:
        lines += [f"## {c['id']} {c['title']}","",c["user"],"","```json",json.dumps(c,ensure_ascii=False,indent=2),"```",""]
    (DATA/"题目与答案.md").write_text("\n".join(lines),encoding="utf-8")
    print("Frozen",len(cases),"cases")


if __name__ == "__main__":
    freeze()
