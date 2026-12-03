"""交易：核对订单，准备报价或取消确认卡。"""
from .expert import compile_expert


TRADE_TOOLS = {
    "get_product_detail",
    "prepare_order", "prepare_cart_order",
    "prepare_cancel",
    "list_my_orders",
    "get_order",
    "get_order_timeline",
    "search_shopping_knowledge",
    "read_tool_evidence",
    "search_history",
}


def build_trade_agent(model, tools, events, execution):
    allowed = [tool for tool in tools if tool.name in TRADE_TOOLS]

    return compile_expert("trade_agent", model, allowed, events, execution)
