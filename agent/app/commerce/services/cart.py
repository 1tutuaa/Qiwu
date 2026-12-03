"""购物袋每次编辑生成新版本。结算页和导购按同一账号、同一版本复用确认卡。"""
import json
import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator
from ..errors import BusinessError
from ..tools.schemas import OrderItem

CartRevision = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


class CartSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: CartRevision
    items: list[OrderItem] = Field(max_length=20)

    @field_validator("items")
    @classmethod
    def distinct_items(cls, items):
        if len({item.skuId for item in items}) != len(items):
            raise ValueError("购物袋中同一 SKU 只能出现一次")
        return items


def cart_action_id(owner, revision):
    return uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["shop-cart", owner, revision])).hex


def cart_lines(items):
    return sorted((item["skuId"], item["quantity"]) for item in items)


async def prepare_cart(gateway, store, owner, session, snapshot, address):
    if not snapshot or not snapshot["items"]:
        raise BusinessError("EMPTY_CART", "购物袋为空，请先将商品加入购物袋。")
    revision, items = snapshot["revision"], snapshot["items"]
    identifier = cart_action_id(owner, revision)
    card = store.find(identifier, owner)
    if card is None:
        if not address or not 5 <= len(address.strip()) <= 240:
            raise BusinessError("ADDRESS_REQUIRED", "请提供此次配送的完整收货地址。")
        quote = await gateway.quote({"items": items, "address": address.strip()})
        if cart_lines(quote["items"]) != cart_lines(items):
            raise BusinessError("QUOTE_MISMATCH", "报价商品与购物袋不一致，请重新核对。")
        card = store.prepare_cart_card(identifier, owner, session, {**quote, "cartRevision": revision})
    if cart_lines(card["payload"]["items"]) != cart_lines(items):
        raise BusinessError("CART_CHANGED", "购物袋已变化，请刷新后重新报价。")
    if address and card["payload"]["address"] != address.strip():
        raise BusinessError("CART_CHANGED", "已有确认单使用其他地址，请在购物袋中点击修改后重新报价。")
    return card
