"""商品卡的统一顺序：先出现的 SKU 固定位置，重复结果更新资料但不移动卡片。"""
import json

from langchain_core.messages import HumanMessage, ToolMessage

from ..agents.results import update_presentation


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


def number_tool_products(call, message, products, incoming):
    """合并当前轮商品，并把同一套展示编号写回本次工具或专家返回的子集。"""
    products = merge_products(products, incoming)
    # 同一工具再次命中旧商品时，也按页面编号返回这个子集。
    incoming_skus = {product["skuId"] for product in incoming}
    numbered = [product for product in products if product["skuId"] in incoming_skus]
    # 编号写进将被检查点保存的工具消息，模型直接读原有工具结果，
    # 不增加额外上下文注入或查询工具。专家局部编号在父图重新分配。
    if (message.artifact or {}).get("presentation") is not None:
        message = update_presentation(call, message, products=numbered)
    else:
        data = {**json.loads(message.content), "products": numbered}
        message = message.model_copy(update={"content": json.dumps(data, ensure_ascii=False)})
    return message, products
