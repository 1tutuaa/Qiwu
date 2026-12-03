"""主导购的记忆写工具。身份来自已鉴权请求，模型只填写偏好的业务字段。"""
from typing import Annotated

from langchain_core.tools import tool
from pydantic import Field, StringConstraints

from ..persistence.preferences import ShoppingPreferences
from .context import TOOL_CALL_ID


Scope = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32),
                  Field(description="默认 ALL（所有商品）。只有买家明确限定商品时才填具体范围，如水杯。")]
Attribute = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24),
                      Field(description="偏好维度，如材质、颜色、选购倾向。")]
Value = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


def build_preference_tools(store, owner, session):
    preferences = ShoppingPreferences(store, owner)

    @tool
    def update_preference(
        attribute: Attribute,
        value: Annotated[Value | None, Field(description="长期倾向，如偏好玻璃；删除时显式填 null。")],
        quote: Annotated[str | None, Field(max_length=160, description="新增或修改时逐字引用本轮买家原话；删除时可省略。")] = None,
        scope: Scope = "ALL",
    ) -> dict:
        """保存、更新或忘记买家的一项长期购物偏好。"""
        preferences.change(session, TOOL_CALL_ID.get(), scope, attribute, value)
        return {"preference_change": {"scope": scope, "attribute": attribute, "value": value}}

    return [update_preference]
