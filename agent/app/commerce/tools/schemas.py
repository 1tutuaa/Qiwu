"""模型工具的公共字段与订单草稿。Field 描述会进入发给模型的参数 schema。"""
from typing import Annotated

from pydantic import BaseModel, Field, ConfigDict


Category = Annotated[
    str,
    Field(min_length=1, max_length=30, description="商品目录中的品类代码。未限定或不确定时用 ALL。"),
]
OrderId = Annotated[str, Field(description="要操作的本人购物订单号，按原始数字字符串传入。")]


class OrderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skuId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$", description="用户从本次会话商品卡中选定的完整规格编号。")
    quantity: int = Field(ge=1, le=20, strict=True, description="该规格的购买件数，取用户明确给出的整数。")


class OrderDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrderItem] = Field(min_length=1, max_length=20, description="本次报价的商品明细，每项包含一个 SKU 和购买件数。")
    address: str = Field(min_length=5, max_length=240, description="用户提供的本单完整收货地址。")
