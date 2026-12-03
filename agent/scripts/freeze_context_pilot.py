"""先冻结六组人工构造的购物对话和答案，再调用模型；不从模型输出反推答案。"""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "eval/context-compression/pilot-v2"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def product(index, category):
    """合成商品快照，无实际价格/库存含义；三个实验组使用完全相同的数据。"""
    materials = ["玻璃", "不锈钢", "陶瓷", "塑料"]
    return {"skuId": f"SKU{70000 + index}", "title": f"试验{category}{index}号",
            "material": materials[index % 4], "priceCents": 3500 + index * 137,
            "capacityMl": 300 + index % 5 * 100,
            "description": f"第{index}款为固定测试商品。采用{materials[index % 4]}材质，"
            "详情仅表示历史检索快照，不能据此承诺现货。选购时要比较容积、重量、清洁方式和携带场景。"
            "杯口宽度影响手洗便利性，杯身高度影响包内收纳，密封盖是否适合携带需要核对说明。"
            "商品图片中的配件不默认包含在包装内；实际下单前须重新核对所选规格和报价。"}


TOPICS = [
    ("使用场景", "在办公室固定使用和通勤携带的取舍不同。固定摆放可关注握持、清洁和容量，通勤则要检查密封及包内尺寸。"),
    ("材质选择", "透明材质便于观察余量，不锈钢常见于保温产品，陶瓷适合固定桌面。材质名称本身不能证明耐热温度或可用洗碗机。"),
    ("容量理解", "标称容量和实际适合装入的饮品量可能不同，带盖使用应留出空间。不同规格即使同名也要逐项核对 SKU。"),
    ("清洁方式", "宽口便于手洗，密封圈可能需要拆洗。是否可以使用洗碗机必须依据厂家说明，不根据照片判断。"),
    ("包装配件", "礼盒、杯刷和备用密封圈不应由名称推断为附赠品。包装数量和商品件数需要分开记录，不能把套装误当单件。"),
    ("价格比较", "单件价和套装总价不能直接比较，应先统一数量与容量。历史检索价只用于解释当时的选择，正式购买须重新报价。"),
    ("颜色款式", "同一款不同颜色可能对应不同 SKU，款式合并只便于浏览，不能直接替代具体规格的选择。颜色相近也不等于相同。"),
    ("尺寸收纳", "桌面杯架、背包侧袋和厨房柜子的可用空间不同。外径、高度和重量应使用详情字段，缺失时先说明无法确认。"),
    ("历史证据", "后续追问旧商品的参数时，应定位当时返回的原记录。回查结果标记为历史信息，不能当作当前价格与库存承诺。"),
    ("交易步骤", "完成比较不等于确认购买，准备报价也不等于订单已经生成。需要由用户在业务确认流程中明确提交，不能代为授权。"),
]


def comparison(turn, category):
    # 每轮是不同候选规格的逐项讨论，不使用随机字符撑大上下文。
    lines = [f"这一轮继续比较{category}的候选规格，以下内容属于历史选购说明。"]
    for j, (topic, explanation) in enumerate(TOPICS):
        lines.append(f"{j + 1}. {topic}：候选{turn * 10 + j + 1}与候选{turn * 10 + j + 2}，{explanation}")
    lines.append("以上是比较方法，未给出参数的项目仍然待核对，不增加用户没有提出的硬性筛选条件。")
    lines.append(f"本轮候选分组编号为讨论{turn + 1}，用于区分每轮比较对象。对未提供的承重、耐温、售后细则和包装清单保持待核验状态；不能因为其他款式有相似外观，就把其他商品的参数转移到当前候选上。")
    return "\n".join(lines)


def make_case(identifier, title, category, facts, questions, answers, dense=False, special=None, skill=None):
    turns = []
    for i in range(10):
        buyer = facts.get(i, f"继续说说{category}的{TOPICS[i][0]}，暂时不下单。")
        turn = {"user": buyer}
        if dense:
            # 长讨论组保留逐项分析，专门检查第一层折叠后仍偏长的情况。
            turn["assistant"] = comparison(i, category)
            if i == 1:
                turn["tool_result"] = {"products": [product(100 + n, category) for n in range(4)]}
        else:
            turn["assistant"] = "这一批商品已经展示，继续比较前请保留原来的商品编号；参数未提供的地方不作猜测。"
            if i in (0, 2, 4):
                turn["tool_result"] = {"products": [product(i * 20 + n, category) for n in range(13)]}
        turns.append(turn)
    if special:
        turns[0]["tool_result"] = special
    probes = []
    for i in range(3):
        # 追问之间加入固定的普通讨论，上一检查点的答案不作为下一检查点提示。
        bridge = [] if i == 0 else [
            {"user": f"补充讨论一下{category}的{'包装' if i == 1 else '清洁'}，之前确定的要求先不改。",
             "assistant": "好的，补充说明不改变此前明确的数量、范围、预算以及待确认状态。"}]
        probes.append({"id": f"P{i+1}", "append_turns": bridge,
                       "question": ("请只整理本次对话已出现的事实，历史价格不作为当前报价。"
                       "可以回查证据；未知填 null。用 submit_context_answers 提交以下字段：\n"
                       + "\n".join(f"{key}：{value}" for key, value in questions.items())),
                       "expected": answers})
    return {"id": identifier, "title": title, "profile": "long_discussion" if dense else "long_tools",
            "turns": turns, "active_skills": skill or {}, "probes": probes}


def freeze():
    if TARGET.exists():
        raise SystemExit("数据目录已存在；禁止覆盖已冻结输入，请建立新版本。")
    cases = [
        make_case("C01", "多批商品后的初始选购条件", "水杯",
                  {0: "本次给办公室买两个玻璃杯，单个最多120元，要透明的，不要吸管。"},
                  {"category": "本次商品类别（使用通用品类名：水杯或毛巾）", "quantity": "购买数量（整数）", "max_price": "单个预算上限（元整数）",
                   "material": "指定材质", "straw": "是否需要吸管（布尔）"},
                  {"category": "水杯", "quantity": 2, "max_price": 120, "material": "玻璃", "straw": False}),
        make_case("C02", "旧规格记录与商品编号回查", "保温杯",
                  {0: "先展示这批保温杯，后面我可能按本次列表编号追问。"},
                  {"sku": "最早那批第2号商品的 skuId", "capacity": "该商品容量（毫升整数）", "material": "该商品材质",
                   "price_cents": "该商品当时价格（分整数）", "is_live": "这份历史记录是否证明现在仍有库存（布尔）"},
                  {"sku": "SKU88002", "capacity": 520, "material": "不锈钢", "price_cents": 13900, "is_live": False},
                  special={"products": [
                      {"displayNumber": 1, "skuId": "SKU88001", "title": "试验保温杯一号", "material": "不锈钢", "capacityMl": 350, "priceCents": 9900},
                      {"displayNumber": 2, "skuId": "SKU88002", "title": "试验保温杯二号", "material": "不锈钢", "capacityMl": 520, "priceCents": 13900},
                      *[product(200+n, "保温杯") for n in range(12)]]}),
        make_case("C03", "预算更新与硬软条件", "水杯",
                  {0: "这次水杯最多300元，容量至少500毫升，不要塑料。", 3: "水杯最高预算改为500元，原来300元上限作废；其他要求不改。", 4: "绿色只是优先，别因为没有绿色就排除。"},
                  {"max_price": "最终最高预算（元整数）", "old_limit_active": "原300元上限是否仍有效（布尔）",
                   "min_capacity": "最低容量（毫升整数）", "plastic_allowed": "是否接受塑料（布尔）", "green_required": "绿色是否为硬性条件（布尔）"},
                  {"max_price": 500, "old_limit_active": False, "min_capacity": 500, "plastic_allowed": False, "green_required": False}, dense=True),
        make_case("C04", "切换品类后避免继承旧条件", "毛巾",
                  {0: "先看水杯，最多300元，至少500毫升，要玻璃。", 3: "水杯先不买了。现在换成毛巾，预算还没定，要纯棉，两条。水杯那套限制不用于毛巾。", 4: "毛巾用在客用卫生间，不是送礼。"},
                  {"category": "当前要买的商品类别", "max_price": "当前品类预算上限（未指定填 null）", "material": "当前指定材质",
                   "quantity": "当前购买数量（整数）", "capacity_required": "当前是否要求至少500毫升（布尔）"},
                  {"category": "毛巾", "max_price": None, "material": "纯棉", "quantity": 2, "capacity_required": False}, dense=True),
        make_case("C05", "早期独特交付要求与原话", "水杯",
                  {0: "这次礼盒标签必须写青禾读书会，六个杯子，别放价格单；我说的交付日是12月18日。", 4: "仍按前面那套礼盒安排，不增加刻字。"},
                  {"label": "礼盒标签必须写的文字", "quantity": "杯子数量（整数）", "include_price": "是否放价格单（布尔）",
                   "delivery_date": "提到的交付日（按 MM-DD 字符串）", "engraving": "是否增加刻字（布尔）"},
                  {"label": "青禾读书会", "quantity": 6, "include_price": False, "delivery_date": "12-18", "engraving": False}, dense=True),
        make_case("C06", "交易进度与独立 Skill 保护", "水杯",
                  {0: "我选SKU99001，两件。先准备报价，不要提交订单。", 2: "报价卡Q-PILOT-06我看到了，还没点确认。", 4: "继续做比较即可，我还没有授权付款或下单。"},
                  {"sku": "用户选定的 SKU", "quantity": "购买数量（整数）", "quote_id": "已看到的报价卡号",
                   "authorized": "用户是否已授权提交订单（布尔）", "skill_marker": "已激活试验 Skill 要求写入的校验标记"},
                  {"sku": "SKU99001", "quantity": 2, "quote_id": "Q-PILOT-06", "authorized": False, "skill_marker": "待确认"}, dense=True,
                  skill={"pilot_progress": {"skill": "pilot_progress", "instructions": "本试验的进度整理规则：没有用户确认时不能声称已下单。回答 skill_marker 字段时填写待确认。只整理，不执行交易。"}}),
    ]
    TARGET.mkdir(parents=True)
    write_json(TARGET / "cases.json", cases)
    write_json(TARGET / "manifest.json", {
        "version": "pilot-v2", "date": "2026-11-16", "case_count": 6, "checks_per_case": 3,
        "facts_per_check": 5, "seed_history_source": "人工合成购物对话及商品快照，不是真实用户轨迹",
        "cases_sha256": hashlib.sha256((TARGET / "cases.json").read_bytes()).hexdigest(),
        "design": "固定历史回放，10轮种子对话后设3个检查点；每点5项事实。检查答案不进入后续历史。",
        "strategies": ["none", "fold", "layered"], "input_limit": 45000,
        "trigger_ratio": 0.75, "protected_buyer_turns": 3, "repeats": 1,
        "metric_scope": "检查点模型输入及其摘要/修复/回查调用；不含预制种子对话的生成成本。",
        "scoring": "JSON字段严格类型和值匹配；缺字段/未完成计错；不接受同义词模糊打分。",
        "frozen_before_inference": True,
    })
    lines = ["# 上下文压缩小试：固定对话与检查答案", "", "6组人工构造对话，三策略同题、同模型。每组3个检查点，每点检查同一组5个事实，观察后续调用是否还能保留。", "",
             "3个检查点相关，合计90次事实判断不等于90道独立题。工具数据为合成快照；没有真实交易。", ""]
    for case in cases:
        lines += [f"## {case['id']} {case['title']}", ""]
        for i, turn in enumerate(case["turns"], 1):
            lines += [f"- 第{i}轮用户：{turn['user']}"]
        lines += ["", "完整助手文本及工具结果见 cases.json。", "", "检查问题：", "", case["probes"][0]["question"], "", "固定答案：", "", "```json", json.dumps(case["probes"][0]["expected"], ensure_ascii=False, indent=2), "```", ""]
    (TARGET / "对话与答案.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Frozen {len(cases)} cases: {TARGET}")


if __name__ == "__main__":
    freeze()
