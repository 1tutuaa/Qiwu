"""HTTP 入参，与模型工具的参数合同分开维护。"""
from pydantic import BaseModel, Field, ConfigDict

from ..services.cart import CartRevision, CartSnapshot


class CartQuoteRequest(BaseModel):
    session_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    cart: CartSnapshot
    address: str = Field(min_length=5, max_length=240)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    cart: CartSnapshot | None = None
    message: str = Field(min_length=1, max_length=3000)

class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cart_revision: CartRevision | None = None
    approved: bool = Field(strict=True)
