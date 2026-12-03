"""把工具产生的展示内容固定在原始买家轮次，刷新及读取旧归档时使用同一投影。"""
import json
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from ..catalog.display import merge_products


def _turn_messages(turn):
    rows, steps, products, sources, cards = [], [], [], {}, {}
    for msg in turn:
        if isinstance(msg, HumanMessage):
            rows.append({"role": "user", "text": msg.content})
        elif isinstance(msg, AIMessage) and msg.content:
            rows.append({"id": msg.id, "role": "assistant", "text": msg.content,
                         "steps": [], "sources": [], "products": []})
        elif isinstance(msg, ToolMessage):
            try:
                data = json.loads(msg.content)
                data = (msg.artifact or {}).get("presentation", data)
                if not isinstance(data, dict):
                    continue
                # 与工具汇合时使用相同规则，刷新后顺序和编号都不改变。
                products = merge_products(products, data.get("products", []))
                for s in data.get("evidence", []):
                    sources[s["id"]] = s
                for card in data.get("cards", data.get("confirmation_cards", [])):
                    cards[card["id"]] = True
                if card := data.get("pending_action"):
                    cards[card["id"]] = True
                if msg.name:
                    status = "error" if "error" in data or data.get("status") == "unverified" else "ok"
                    steps.append({"tool": data.get("agent", msg.name),
                                  "status": "partial" if data.get("status") == "partial" else status})
            except (ValueError, TypeError, KeyError):
                continue
    if products or sources or steps or cards:
        # 同轮可能有多次模型回复，只挂一次。工具已完成但正文中断时也能恢复展示。
        if not rows or rows[-1]["role"] != "assistant":
            rows.append({"role": "assistant", "text": ""})
        rows[-1].update(products=products, sources=list(sources.values()), steps=steps)
        if cards:
            rows[-1]["action_ids"] = list(cards)
    return rows


def visible_history(history):
    result, turn = [], []
    for msg in history:
        if isinstance(msg, HumanMessage) and turn:
            result.extend(_turn_messages(turn))
            turn = []
        turn.append(msg)
    return result + _turn_messages(turn)
