"""购物袋和导购报价共用的订单明细。"""
from pydantic import BaseModel, ConfigDict, Field


class OrderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skuId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$", description="用户从本次会话商品卡中选定的完整规格编号。")
    quantity: int = Field(ge=1, le=20, description="该规格的购买件数，取用户明确给出的整数。", strict=True)
