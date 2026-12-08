"""模型工具的公共字段与订单草稿。Field 描述会进入发给模型的参数 schema。"""
from typing import Annotated

from pydantic import BaseModel, Field, ConfigDict

from ..order_types import OrderItem


Category = Annotated[
    str,
    Field(min_length=1, max_length=30, description="商品目录中的品类代码。未限定或不确定时用 ALL。"),
]
OrderId = Annotated[str, Field(description="要操作的本人购物订单号，按原始数字字符串传入。")]


class OrderDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrderItem] = Field(min_length=1, max_length=20, description="本次报价的商品明细，每项包含一个 SKU 和购买件数。")
    address: str = Field(min_length=5, max_length=240, description="用户提供的本单完整收货地址。")
