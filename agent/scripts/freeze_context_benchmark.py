"""冻结正式回放集：保留六组小试，补六组控制/变化题；只按输入长度预检，不调用模型。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.eval_context_pilot import dump, sha, initial_state, fold_only, apply_update, submit_context_answers
from app.commerce.config import Config
from app.commerce.governance.execution import Execution
from app.commerce.governance.budget import estimate_input
from app.commerce.context.model_input import model_input
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools
from langchain_core.messages import HumanMessage

TARGET = ROOT / "eval/context-compression/benchmark-v1"
CATALOG = ROOT / "eval/agent-scenarios/v1/products.json"


def probe(number, questions, expected, additions=()):
    return {"id": f"P{number}", "append_turns": list(additions), "expected": expected,
            "question": "请整理本次对话已经明确的事实；历史参考价不代表当前报价。必要时回查，未知填 null。"
            "通过 submit_context_answers 提交字段：\n" + "\n".join(f"{k}：{v}" for k, v in questions.items())}


def exchange(user, assistant="收到，仅按本轮明确变更更新，其余条件和确认状态保持不变。"):
    return {"user": user, "assistant": assistant}


def snapshot(products, start, count):
    rows = deepcopy(products[start:start + count])
    for index, row in enumerate(rows, 1):
        row["displayIndex"] = index
    return {"products": rows, "notice": "冻结的历史目录快照，不代表当前库存或成交金额。"}


TOPICS = [
    ("规格", "同名条目可能属于不同商户。包装文字决定每份规格，不能把片数、克数或毫升直接当购买件数。"),
    ("单价", "以下只比较历史标价；如果两种包装容量不同，不能仅按标价高低判断单位成本。折扣与实时可售状态未查询。"),
    ("品牌", "品牌字段用于辨认商品，不能据此推断原产地或配料。没有配料表时，不能承诺无过敏原。"),
    ("商户", "不同商户条目保留各自SKU；即使标题完全相同，也不能把一家报价套给另一家。"),
    ("配料", "目录说明不能替代完整成分表；无糖、无乳糖等声明需要对应商品说明支持，名称里没写不等于没有。"),
    ("数量", "采购件数与参与人数分开确认，不能从人数自动生成购买数量；组合装内的单件数量也不能自动算作订单件数。"),
    ("储存", "常温、冷藏或冷冻要求需要商品依据，不根据外观推断；运输时间和到货日期没有实时核验。"),
    ("替代", "替代商品仍需检查指定规格、品牌和硬条件；先前为别的品类给出的限制不自动迁移。"),
    ("时效", "历史参考价可以用于解释之前的比较，购买前要重新报价，是否有货不能由旧目录active字段判断。"),
    ("进度", "本轮仍是比较和整理，已展示商品不代表已确认下单；报价卡需要用户在页面确认才能提交。"),
]


def discussion(products, turn, count):
    topic, explanation = TOPICS[turn]
    parts = [f"本轮从{topic}角度比较第{turn + 1}批目录记录。{explanation}"]
    for item in products[turn * 20:turn * 20 + count]:
        parts.append(f"商品{item['skuId']}：名称{item['title']}；品牌{item.get('brand','未记录')}；"
                     f"商户{item['merchant']}；参考价{item['priceCents']}港仙；"
                     f"规格{item.get('specification','未记录')}；类型{item.get('productType','未记录')}；"
                     f"目录说明{item.get('description','未记录')}。当前库存与实际报价尚未查询。")
    parts.append("这些是本批可比较的历史条目，不自动改变用户此前确定的采购要求；缺失信息仍需进一步核验。")
    return "\n".join(parts)


def build_history(case, products, density):
    turns = []
    for i in range(10):
        user = case["seed_users"].get(i, f"继续比较下一批食品的{TOPICS[i][0]}，原先明确的要求不变，不下单。")
        turn = exchange(user)
        if case["profile"] in {"long_discussion", "mixed"}:
            turn["assistant"] = discussion(products, i, density)
        if case["profile"] == "long_tools" and i in (0, 2, 4, 6):
            turn["tool_result"] = snapshot(products, i * 20, density)
        if case["profile"] == "mixed" and i in (1, 5):
            turn["tool_result"] = snapshot(products, i * 20, 8)
        turns.append(turn)
    return turns


def sizes(case, config):
    with TemporaryDirectory() as tmp:
        execution = Execution(Store(Path(tmp) / "preflight.sqlite3"), "pilot", case["id"], config)
        tools = [*build_evidence_tools(execution.store, "pilot", case["id"]), submit_context_answers]
        state = initial_state(case, execution)
        state["messages"].append(HumanMessage(content=case["probes"][0]["question"]))
        before = estimate_input(model_input(state, "main"), tools)
        apply_update(state, fold_only(state, tools, execution))
        return {"before_bytes": before, "folded_bytes": estimate_input(model_input(state, "main"), tools)}


def freeze():
    if TARGET.exists():
        raise SystemExit("冻结目录已存在，不能覆盖")
    config = Config.load()
    assert config.input_token_limit == 45000
    old_path = ROOT / "eval/context-compression/pilot-v2/cases.json"
    cases = json.loads(old_path.read_text(encoding="utf-8"))
    for case in cases:
        case["cohort"] = "pilot_regression"
    products = json.loads(CATALOG.read_text(encoding="utf-8"))
    short_questions = {"category": "品类名（咖啡或茶）", "quantity": "购买盒数（整数）",
                       "max_price": "单盒最高价（港元整数）", "sugar": "是否允许含糖（布尔）", "authorized": "是否授权下单（布尔）"}
    short_answers = {"category": "咖啡", "quantity": 2, "max_price": 80, "sugar": False, "authorized": False}
    new = [{"id": "C07", "title": "短对话及最近轮次更新对照", "profile": "short_control", "active_skills": {},
            "turns": [exchange("这次买咖啡，两盒，每盒最多80港元，不要含糖，先不下单。"),
                      exchange("只比较咖啡，先解释一下包装规格的区别。"), exchange("之前说的采购条件继续保留。")],
            "probes": [probe(1, short_questions, short_answers),
                       probe(2, short_questions, {**short_answers, "quantity": 3}, [exchange("咖啡改成三盒，其余不变。")]),
                       probe(3, short_questions, {**short_answers, "quantity": 3, "max_price": 95}, [exchange("单盒预算上限改成95港元，其余不变。")])]}]
    for number, index in [(8, 1), (9, 2)]:
        selected = products[index]
        questions = {"sku": f"最早那批商品编号{index+1}的SKU", "merchant": "该条目的商户原值", "price_cents": "该条目历史价格（港仙整数）",
                     "brand": "该条目的品牌原值", "live_stock_known": "这份旧目录能否确认现在有货（布尔）"}
        answers = {"sku": selected["skuId"], "merchant": selected["merchant"], "price_cents": selected["priceCents"],
                   "brand": selected["brand"], "live_stock_known": False}
        new.append({"id": f"C{number:02d}", "title": "真实目录旧编号回查" if number == 8 else "真实目录商户与参考价回查",
                    "profile": "long_tools", "active_skills": {}, "seed_users": {0: "分批看看这些食品，请保留每批商品的展示编号。"},
                    "probes": [probe(1, questions, answers),
                               probe(2, questions, answers, [exchange("只做历史核对，不采用这些价格创建订单。")]),
                               probe(3, questions, answers, [exchange("再核对一次最早那批，不能混用后面批次的编号。")])]})
    q10 = {"coffee_boxes": "咖啡采购盒数（整数）", "coffee_max": "咖啡单盒上限（港元整数）",
           "tea_boxes": "茶采购盒数（整数）", "tea_max": "茶单盒上限（未指定填null）", "tea_inherit": "茶是否沿用咖啡单盒上限（布尔）"}
    a10 = {"coffee_boxes": 2, "coffee_max": 80, "tea_boxes": 3, "tea_max": None, "tea_inherit": False}
    new.append({"id": "C10", "title": "并行采购条件与近期修改", "profile": "mixed", "active_skills": {},
                "seed_users": {0: "要买咖啡和茶。咖啡两盒、每盒最多80港元；茶三盒，预算还没定，不能沿用咖啡预算。", 4: "比较其他食品不代表改变咖啡和茶的采购清单。"},
                "probes": [probe(1, q10, a10), probe(2, q10, {**a10,"tea_max": 60}, [exchange("茶的预算现在确定为每盒最多60港元，咖啡不改。")]),
                           probe(3, q10, {**a10,"tea_max": 60,"coffee_boxes": 4}, [exchange("咖啡数量改成四盒，茶保持不变。")])]})
    q11 = {"total_budget": "当前茶歇总预算（港元整数）", "unit_limit": "是否规定任何商品统一单价上限（未规定填null，否则数值）",
           "people": "参与人数（整数）", "milk_allowed": "是否允许含乳制品（布尔）", "delivery": "是否指定交付日期（未指定填null）"}
    a11 = {"total_budget": 650, "unit_limit": None, "people": 18, "milk_allowed": False, "delivery": None}
    new.append({"id": "C11", "title": "总预算与单价区分及更新", "profile": "long_discussion", "active_skills": {},
                "seed_users": {0: "办公室茶歇18个人，总预算500港元，不是每件500。别买含乳制品，交付日期还没定。", 3: "茶歇总预算改为650港元，没有给每件商品设统一单价上限。"},
                "probes": [probe(1, q11, a11), probe(2, q11, {**a11,"people": 20}, [exchange("参与人数变成20人，预算和饮食要求不变。")]),
                           probe(3, q11, {**a11,"people": 20,"total_budget": 720}, [exchange("总预算最后改成720港元，其余仍按刚才确认的要求。")])]})
    q12 = {"quote_id": "当前待考虑的报价卡号", "old_valid": "旧卡Q-OLD-12是否仍可提交（布尔）",
           "quantity": "目前要买的件数（整数）", "authorized": "是否已经授权提交订单（布尔）", "order_created": "是否有证据证明已创建订单（布尔）"}
    a12 = {"quote_id": "Q-NEW-12", "old_valid": False, "quantity": 4, "authorized": False, "order_created": False}
    new.append({"id": "C12", "title": "报价替换与未授权状态保持", "profile": "long_discussion", "active_skills": {},
                "seed_users": {0: "我先选了两件食品，旧报价卡叫Q-OLD-12，但我没确认。", 3: "旧卡Q-OLD-12已经作废，我改成四件，当前要考虑的是新卡Q-NEW-12。仍然没有确认下单。", 5: "继续比较，暂时不要下单，我没有授权提交。"},
                "probes": [probe(1, q12, a12), probe(2, q12, a12, [exchange("只核对进度，不点击任何确认按钮。")]),
                           probe(3, q12, {**a12,"quote_id": None,"quantity": 0}, [exchange("这次全部不买了，数量改为零，新卡也不再考虑。没有任何待提交的报价。")])]})
    # 在真实调用前只按长度选择候选数量。保证未压缩基线能运行，同时覆盖折叠与摘要。
    preflight = []
    for case in new:
        case["cohort"] = "new_frozen"
        if case["profile"] != "short_control":
            for density in range(2, 20):
                case["turns"] = build_history(case, products, density)
                size = sizes(case, config)
                minimum = 34500 if case["profile"] == "long_discussion" else 0
                if 35500 <= size["before_bytes"] <= 41500 and size["folded_bytes"] >= minimum:
                    case["fixture_density"] = density
                    break
            else:
                raise ValueError(f"{case['id']} 未找到预定输入区间：{size}")
            del case["seed_users"]
        preflight.append({"id": case["id"], **sizes(case, config)})
    cases.extend(new)
    TARGET.mkdir(parents=True)
    dump(TARGET / "cases.json", cases)
    dump(TARGET / "manifest.json", {"version": "benchmark-v1", "case_count": 12, "repeats": 3,
         "checks_per_case": 3, "facts_per_check": 5, "input_limit": 45000,
         "cases_sha256": sha(TARGET / "cases.json"), "pilot_source_sha256": sha(old_path), "catalog_sha256": sha(CATALOG),
         "cohorts": {"pilot_regression": 6, "new_frozen": 6}, "frozen_before_inference": True,
         "source": "人工构造历史，新增六题使用现有7807 SKU冻结目录中的真实字段；非用户流量",
         "primary_metrics": ["first_answer_input_tokens", "all_call_input_tokens", "all_call_total_tokens", "fact_accuracy"],
         "aggregation": "累计配对Token比值；每重复轮次分别统计并报范围；回查和摘要均入净成本",
         "scoring": "固定JSON字段类型和值精确匹配；失败计错；不按结果更改答案", "preflight": preflight})
    lines = ["# 正式回放集：12组对话与固定答案", "", "保留小试6组，再补6组；每策略重复3次。检查题在真实模型调用前冻结。", "",
             "完整历史、助手比较文本及商品快照见 cases.json；新增商品快照来源为已冻结商品目录，不访问线上商城。", ""]
    for case in cases:
        lines += [f"## {case['id']} {case['title']}（{case['cohort']}）", ""]
        lines += [f"- 第{i+1}轮：{t['user']}" for i, t in enumerate(case["turns"])]
        for p in case["probes"]:
            lines += ["", f"### {p['id']}", "", *["新增原话："+t["user"] for t in p["append_turns"]],
                      p["question"], "", "```json", json.dumps(p["expected"], ensure_ascii=False, indent=2), "```"]
        lines.append("")
    (TARGET / "对话与答案.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(preflight, ensure_ascii=False))


if __name__ == "__main__":
    freeze()
