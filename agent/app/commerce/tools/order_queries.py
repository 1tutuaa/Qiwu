"""查询当前买家的订单列表、订单详情和状态轨迹。"""
from langchain_core.tools import tool

from .schemas import OrderId


def build_order_query_tools(gateway):
    @tool
    async def list_my_orders() -> dict:
        """查询当前登录用户最近的购物订单，返回真实订单号和付款状态。"""
        return {"orders": await gateway.mine()}
    @tool
    async def get_order(orderId: OrderId) -> dict:
        """查询本人订单的商品明细、总价、收货地址、付款与关闭状态。"""
        return await gateway.detail(orderId)
    @tool
    async def get_order_timeline(orderId: OrderId) -> dict:
        """查询本人订单的创建、付款、取消或超时关闭记录。"""
        return {"timeline": await gateway.timeline(orderId)}
    return [list_my_orders, get_order, get_order_timeline]
