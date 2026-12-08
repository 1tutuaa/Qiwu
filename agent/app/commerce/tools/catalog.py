"""导购商品工具只读取 Python 商品知识库，真实成交价和库存由报价接口核验。"""
from typing import Annotated, Any, Literal

from langchain_core.tools import tool
from pydantic import Field

from ..errors import BusinessError
from ..persistence.catalog import CatalogEvidence
from .price_source import check_price_source


def prepare_search_args(
    args: dict[str, Any],
    *,
    buyer_text: str,
    account_preferences: list[dict[str, str]] | None,
) -> dict[str, Any]:
    """按买家本轮原话校正包装类型、核对价格上限。主导购还需核对账号材质偏好。"""
    if (
        args.get("unitSizeOrder") in {"large_first", "small_first"}
        and args.get("productType") in {"罐装", "听装"}
        and "瓶" in buyer_text
        and "罐" not in buyer_text
        and "听" not in buyer_text
    ):
        # 买家改选瓶装时，清除沿用的罐装条件。检查点中的原始工具调用保留原样。
        args = {**args, "productType": ""}

    check_price_source(buyer_text, args.get("maxPriceCents"))
    if account_preferences is not None:
        _check_memory_material(buyer_text, account_preferences, args)
    return args


def _check_memory_material(
    buyer_text: str, account_preferences: list[dict[str, str]], args: dict[str, Any]
) -> None:
    material = args.get("material")
    if not material or not isinstance(material, str) or material not in (args.get("preferences") or ""):
        return
    if material in buyer_text:
        return
    if any(material in item["value"] for item in account_preferences):
        raise BusinessError(
            "MATERIAL_CONFLICT",
            "买家本轮未指定这项材质，账号偏好只填 preferences。"
            "如在延续此前明确要求的硬条件，请核对原话，硬材质仅填 material。",
        )


def build_catalog_tools(catalog, store, owner, session):
    evidence = CatalogEvidence(store)
    product_types = sorted(catalog.product_types) if catalog else []

    categories = catalog.categories if catalog else []
    category_choices = Literal["ALL", *categories]

    def record(result):
        # 证据始终绑定已认证用户/会话，搜索专家与交易专家才能安全地交接 SKU。
        evidence.remember(owner, session, result["products"])
        return {**result, "notice": "商品资料为导购目录参考价，实时库存及成交金额以订单报价为准。"}

    @tool
    async def product_search_tool(
        query: Annotated[str, Field(max_length=120, description="商品名称、检索关键词或用途；偏好单独填写。")] = "",
        preferences: Annotated[str, Field(max_length=400, description="仅用于语义排序的自然语言偏好，例如最好是玻璃、便于携带、200元左右。可来自本次请求或与当前商品相关的已知长期偏好，以本次要求为准。")] = "",
        category: Annotated[category_choices, Field(description="商品目录中的品类，未限定时用 ALL。")] = "ALL",
        maxPriceCents: Annotated[int | None, Field(ge=0, description="单件商品的参考价上限，单位为港仙。例如 300 港元填 30000。")] = None,
        material: Annotated[str, Field(description="仅限买家明确要求的硬条件。按平时喜好选购时留空，材质只进 preferences。")] = "",
        excludedMaterials: Annotated[list[str] | None, Field(description="用户明确排除的材质列表。")] = None,
        unitSizeOrder: Annotated[Literal["relevance", "large_first", "small_first"], Field(
            description="单瓶/单件容量偏好：喜欢大瓶或大容量用 large_first，喜欢小瓶用 small_first；未提容量排序用 relevance。只调顺序，不设下限。"
        )] = "relevance",
        minCapacityMl: Annotated[int | None, Field(ge=0, description="买家明确要求的容量下限，单位毫升。容量偏好、导购列出的选项或未指定容量时省略。")] = None,
        after: Annotated[str, Field(description="同一查询翻页时原样传入上页返回的 nextCursor，第一页省略。")] = "",
        productType: Annotated[str, Field(
            description=f"买家明确要找的目录类型，可选：{'、'.join(product_types)}。只描述用途时省略。",
        )] = "",
    ) -> dict:
        """按名称或使用需求查找候选商品，返回 SKU、规格和参考价。"""
        # Globex 的检索合同以这一次工具调用为准；会话里以前挑过的商品不会追加过滤条件。
        filters = {"maxPriceCents": maxPriceCents, "material": material,
                   "excludedMaterials": excludedMaterials or [], "minCapacityMl": minCapacityMl}
        if unitSizeOrder != "relevance":
            filters["unitSizeOrder"] = unitSizeOrder
        return record(await catalog.search(query, category, filters, after, productType, preferences=preferences))

    @tool
    async def get_product_detail(
        skuId: Annotated[str, Field(description="要核对的完整商品规格编号，例如 SKUHK-P000003983-PARKNSHOP。")],
    ) -> dict:
        """已知 SKU 时查询该规格的详情和参考价。实时库存和成交价以订单报价为准。"""
        return record(catalog.detail(skuId, {}))

    return [product_search_tool, get_product_detail]
