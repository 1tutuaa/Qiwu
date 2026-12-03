"""选购：搜索商品、比较规格并检索指南。"""
from .expert import compile_expert


SEARCH_TOOLS = {
    "tavily_search",
    "tavily_extract",
    "product_search_tool",
    "get_product_detail",
    "search_shopping_knowledge",
    "read_tool_evidence",
    "search_history",
}


def build_search_agent(model, tools, events, execution):
    allowed = [tool for tool in tools if tool.name in SEARCH_TOOLS]

    return compile_expert("search_agent", model, allowed, events, execution)
