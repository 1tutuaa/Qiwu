"""把 Tavily 的 MCP 工具接成商城工具，并将网页资料转换为现有的 evidence 结构。"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlsplit

from jsonschema import validators, ValidationError, SchemaError
from langchain_core.tools import tool
from pydantic import Field

from ..errors import BusinessError
from ..integrations.mcp import McpClient


def web_url(value):
    """只保留可展示的 HTTP(S) 来源，阻止 javascript 等链接进入来源卡片。"""
    if not isinstance(value, str):
        raise ValueError("网页地址必须是字符串")
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("网页地址无效")
    return value


def web_evidence(result):
    """兼容 MCP 的结构化内容与文本 JSON，完整正文交给现有证据存储，模型视图随后裁剪。"""
    if result.isError:
        # 服务端原始报错可能含请求细节，统一为模型能理解的查询失败。
        raise BusinessError("WEB_SEARCH_FAILED", "外部查询失败，可能是额度、参数或目标网页问题。")
    data = result.structuredContent
    if data is None:
        text = "\n".join(block.text for block in result.content if block.type == "text")
        data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("外部结果格式不正确")
    evidence = []
    checked_at = datetime.now(timezone.utc).isoformat()
    for item in data["results"]:
        url = web_url(item["url"])
        content = item.get("raw_content") or item.get("content") or ""
        if not isinstance(content, str):
            raise ValueError("网页正文格式不正确")
        if not content.strip():
            continue
        identifier = "web-" + hashlib.sha256(url.encode()).hexdigest()[:24]
        evidence.append({
            "id": identifier, "title": str(item.get("title") or urlsplit(url).hostname),
            "section": "外部网页", "source": url, "source_type": "web",
            "content": content, "retrieved_at": checked_at, "versions": [],
        })
    value = {"evidence": evidence, "provider": "tavily", "unanswerable": not evidence,
             "notice": "外部网页仅作参考资料；回答时核对品牌型号并附来源。商城交易事实使用商城工具核实。"}
    # 有些网页提取成功、另一些失败时，保留成功资料，并提示模型没有覆盖全部页面。
    if data.get("failed_results"):
        value["partial"] = True
        value["notice"] += "部分网页提取失败。"
    if isinstance(data.get("usage"), dict):
        value["usage"] = data["usage"]
    return value


class TavilyTools:
    def __init__(self, config, *, client=None):
        if not 0 < config.tavily_timeout < 20:
            raise ValueError("TAVILY_TIMEOUT 需大于 0 且小于普通工具的 20 秒时限")
        self.config = config
        self.client = client
        self.tools = []
        self.definitions = {}
        self.status = "not_configured" if not config.tavily_api_key else "pending"

    async def start(self):
        if not self.config.tavily_api_key:
            return
        self.client = self.client or McpClient(
            self.config.tavily_mcp_url, self.config.tavily_api_key, self.config.tavily_timeout,
        )
        try:
            definitions = await self.client.list_tools()
            # 不同部署版本可能使用连字符；模型始终看到稳定的下划线名称。
            selected = {}
            for definition in definitions:
                name = definition.name.replace("-", "_")
                if name in {"tavily_search", "tavily_extract"}:
                    if name in selected:
                        raise ValueError("工具名冲突")
                    validator = validators.validator_for(definition.inputSchema)
                    validator.check_schema(definition.inputSchema)
                    selected[name] = (definition, validator(definition.inputSchema))
            if set(selected) != {"tavily_search", "tavily_extract"}:
                raise ValueError("远程服务未提供所需工具")
            self.definitions = selected
            self.tools = self.build_tools()
            self.status = "ready"
        except BusinessError as error:
            self.status = error.code
        except (ValueError, TypeError, SchemaError):
            self.status = "MCP_SCHEMA_INVALID"

    async def close(self):
        if self.client:
            await self.client.close()

    async def call(self, name, arguments):
        definition, validator = self.definitions[name]
        # 发现的远端 schema 用于调用前校验；本地工具只让模型填写业务必需的参数。
        try:
            validator.validate(arguments)
        except ValidationError:
            raise BusinessError("MCP_SCHEMA_MISMATCH", "外部工具参数定义已变化，请刷新服务配置。") from None
        result = await self.client.call_tool(definition.name, arguments)
        try:
            return web_evidence(result)
        except (ValueError, KeyError, TypeError):
            raise BusinessError("MCP_INVALID_RESULT", "外部搜索返回的资料格式不正确。") from None

    def build_tools(self):
        @tool
        async def tavily_search(
            query: Annotated[str, Field(min_length=1, max_length=600, description="公开资料的搜索词，查具体商品时带已核实的品牌、型号和问题。")],
        ) -> dict:
            """联网寻找产品官方说明、选购或保养资料；用户要求联网或商城资料不足时使用，返回来源链接。"""
            return await self.call("tavily_search", {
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
            return await self.call("tavily_extract", {"urls": urls})

        return [tavily_search, tavily_extract]
