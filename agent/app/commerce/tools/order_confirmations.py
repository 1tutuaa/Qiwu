"""准备下单和取消订单的确认卡。买家确认后由业务服务提交交易。"""
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import Field

from ..persistence.catalog import CatalogEvidence
from ..services.cart import prepare_cart
from .context import TOOL_CALL_ID
from .schemas import OrderDraft, OrderId


def build_order_confirmation_tools(gateway, store, owner, session):
    evidence = CatalogEvidence(store)

    @tool
    async def prepare_order(
        draft: Annotated[OrderDraft, Field(description="本次购买的商品明细和收货地址，信息齐全后提交报价。")],
    ) -> dict:
        """生成报价确认卡。用户点击确认后才创建订单和预占库存，付款由用户另行操作。"""
        draft = OrderDraft.model_validate(draft)
        # 固定工具调用 ID 恢复原卡；中断恢复不能暗中更换报价内容。
        saved = store.prepared(owner, session, "order", TOOL_CALL_ID.get())
        if saved:
            return {"pending_action": saved, "executed": False}
        evidence.require(owner, session, draft.items)
        quote = await gateway.quote(draft.model_dump())
        return {"pending_action": store.prepare(owner, session, "order", quote, TOOL_CALL_ID.get()), "executed": False}

    @tool
    async def prepare_cancel(orderId: OrderId) -> dict:
        """核实本人待付款订单后生成取消确认卡；用户点击后才取消并释放库存。"""
        saved = store.prepared(owner, session, "cancel", TOOL_CALL_ID.get())
        if saved:
            return {"pending_action": saved, "executed": False}
        preview = await gateway.preview(orderId)
        if not preview["allowed"]:
            return {"executed": False, "preview": preview}
        return {"pending_action": store.prepare(owner, session, "cancel", {"orderId": orderId, "preview": preview}, TOOL_CALL_ID.get()), "executed": False}

    @tool
    async def prepare_cart_order(config: RunnableConfig, address: Annotated[str, Field(
        description="本单买家提供的完整收货地址。尚未提供时留空，以查找已有确认单。")] = "") -> dict:
        """读取买家本轮购物袋，复用或生成订单确认卡。商品与件数由购物袋提供。"""
        card = await prepare_cart(gateway, store, owner, session, config["configurable"].get("cart"), address)
        return {"pending_action": card, "executed": card["status"] == "DONE"}

    return [prepare_order, prepare_cancel, prepare_cart_order]
