"""专家输出的核验，以及供模型和页面分别读取的结果。"""
import json
import re

from langchain_core.messages import ToolMessage

from ..skills import LOAD_SKILL


def collect_result(role, state, execution=None):
    # 沿用 Globex 的证据交接：商品卡、规则、卡片 ID 只取自实际工具返回。
    # 子专家自由文本不能凭空创建一张卡，也不能把猜测的 SKU 写成已验证商品。
    products, sources, cards, refs, orders = {}, {}, {}, [], []
    for msg in state["messages"]:
        if not isinstance(msg, ToolMessage) or msg.name == LOAD_SKILL:
            continue
        data = json.loads(msg.content)
        ref = (msg.artifact or {}).get("evidence_ref")
        if execution and ref and data.get("evidence_ref") == ref:
            # 大结果在工具节点可能已投影。交付时从本账号、本会话的证据取完整卡片和规则。
            data = json.loads(execution.evidence.payload(execution.owner, execution.session, ref))
        for product in data.get("products", []):
            products[product["skuId"]] = product
        for source in data.get("evidence", []):
            sources[source["id"]] = source
        if card := data.get("pending_action"):
            cards[card["id"]] = card
        if ref := (msg.artifact or {}).get("evidence_ref"):
            refs.append(ref)
        if msg.name in {"list_my_orders", "get_order", "get_order_timeline"} and "error" not in data:
            orders.append(data)
    summary = str(state["messages"][-1].content)
    verified = set(products)
    for card in cards.values():
        verified.update(item["skuId"] for item in card["payload"].get("items", []))
    for result in orders:
        for order in result.get("orders", [result]):
            verified.update(item["skuId"] for item in order.get("items", []) if "skuId" in item)
    mentioned = set(re.findall(r"(?<![A-Za-z0-9])SKU[A-Za-z0-9_-]+", summary, re.I))
    unverified = {sku for sku in mentioned if sku.upper() not in {v.upper() for v in verified}}
    if unverified:
        summary = "专家结论包含未经核实的 SKU，请依据实际商品卡或重新核对。"
    status = "partial" if state.get("partial") else "completed"
    return {"agent": role, "status": "unverified" if unverified else status,
            "summary": summary, "products": list(products.values()), "evidence": list(sources.values()),
            "cards": list(cards.values()), "evidence_refs": list(dict.fromkeys(refs)),
            "verified_skus": sorted(verified)}


def result_message(call, result):
    # artifact 保留页面重建需要的原始卡片。模型只接收小视图，避免多个专家把同一份大结果重复塞入上下文。
    view = {k: v for k, v in result.items() if k not in {"products", "evidence", "cards"}}
    if "agent" in result:
        # 每张展示卡都保留编号与 SKU，不能页面有第九张、模型却只看到前八张。
        # 仍仅传必要字段，完整证据通过 evidence_refs 回查。
        view["products"] = [{k: p.get(k) for k in ("displayIndex", "skuId", "title", "specification", "priceCents", "material", "capacityMl")}
                            for p in result["products"]]
        view["sources"] = [{**{k: e.get(k) for k in ("id", "title", "section", "source")},
                            "excerpt": str(e.get("content", ""))[:400]} for e in result["evidence"][:4]]
        view["confirmation_cards"] = [{"id": c["id"], "kind": c["kind"], "status": c["status"]}
                                      for c in result["cards"]]
    return ToolMessage(content=json.dumps(view, ensure_ascii=False), artifact={"presentation": result},
                          tool_call_id=call["id"], name=call["name"])


def update_presentation(call, message, **changes):
    """更新完整展示结果和对应的模型视图，同时保留证据引用。"""
    artifact = message.artifact
    result = {**artifact["presentation"], **changes}
    updated = result_message(call, result)
    updated.artifact = {**artifact, **updated.artifact}
    return updated
