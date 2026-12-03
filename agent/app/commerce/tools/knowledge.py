"""RAG 解释选购与交易规则；实时价格、库存、付款状态走 Java 工具。"""
from typing import Annotated
from langchain_core.tools import tool
from pydantic import Field
from .schemas import Category

def build_knowledge_tools(knowledge, evidence):
    @tool
    async def search_shopping_knowledge(
        query: Annotated[str, Field(description="需要查证的选购、商品使用或交易规则问题。")],
        category: Category = "ALL",
    ) -> dict:
        """检索选购指南、商品使用说明和商城付款取消规则，并返回出处；不能用于判断实时库存。"""
        result = await knowledge.search(query, category, "shop-v1")
        evidence.extend(result.get("evidence", []))
        return result
    return [search_shopping_knowledge]
