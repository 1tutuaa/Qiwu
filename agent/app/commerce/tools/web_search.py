"""向模型开放网页搜索和正文提取。"""
from typing import Annotated

from langchain_core.tools import BaseTool, tool
from pydantic import Field

from ..errors import BusinessError
from ..integrations.tavily import TavilyClient, web_url


def build_web_tools(tavily: TavilyClient) -> list[BaseTool]:
    if tavily.status != "ready":
        return []

    @tool
    async def tavily_search(
        query: Annotated[str, Field(min_length=1, max_length=600, description="公开资料的搜索词，查具体商品时带已核实的品牌、型号和问题。")],
    ) -> dict:
        """联网寻找产品官方说明、选购或保养资料；用户要求联网或商城资料不足时使用，返回来源链接。"""
        return await tavily.call("tavily_search", {
            "query": query, "max_results": 5, "search_depth": "basic",
            "include_raw_content": False,
        })

    @tool
    async def tavily_extract(
        urls: Annotated[list[str], Field(min_length=1, max_length=2, description="需要核对正文的网页链接，优先使用搜索结果或买家提供的链接。")],
    ) -> dict:
        """读取已找到网页的正文；搜索片段不足时使用，一次最多读取两个网页。"""
        try:
            urls = [web_url(url) for url in urls]
        except ValueError:
            raise BusinessError("INVALID_ARGUMENTS", "请提供有效的 HTTP(S) 网页链接。") from None
        return await tavily.call("tavily_extract", {"urls": urls})

    return [tavily_search, tavily_extract]
