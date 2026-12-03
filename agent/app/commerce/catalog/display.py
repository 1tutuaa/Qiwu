"""商品卡的统一顺序：先出现的 SKU 固定位置，重复结果更新资料但不移动卡片。"""
import json

from langchain_core.messages import HumanMessage, ToolMessage


def merge_products(existing, incoming):
    """按输入顺序去重，并从 1 编号；不信任工具或专家传来的局部编号。"""
    by_sku = {product["skuId"]: product for product in existing}
    for product in incoming:
        by_sku[product["skuId"]] = product
    # 返回副本，不修改工具证据或另一条消息里的商品对象。
    return [{**product, "displayIndex": index}
            for index, product in enumerate(by_sku.values(), start=1)]


def message_products(message):
    """普通工具读取正文；专家读取用于页面回放的完整展示结果。"""
    if not isinstance(message, ToolMessage):
        return []
    data = (message.artifact or {}).get("presentation")
    if data is None:
        data = json.loads(message.content)
    return data.get("products", []) if isinstance(data, dict) else []


def current_turn_products(messages):
    """只累计当前买家轮次的商品；下一次发言重新从商品 1 开始。"""
    products = []
    for message in messages:
        if isinstance(message, HumanMessage):
            products = []
        elif isinstance(message, ToolMessage):
            products = merge_products(products, message_products(message))
    return products
