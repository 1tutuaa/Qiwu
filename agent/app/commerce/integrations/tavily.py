"""通过 MCP 发现和调用 Tavily 搜索服务，将返回的网页转换成商城证据。"""
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit

from jsonschema import validators, ValidationError, SchemaError

from ..errors import BusinessError
from .mcp import McpClient


WEB_TOOL_NAMES = frozenset({"tavily_search", "tavily_extract"})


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


def web_observation_facts(name, result, evidence_ref=None, read_evidence=None):
    """长网页按全文判断是否重复。计费与获取时间只保存在原始证据里。"""
    if name in WEB_TOOL_NAMES and read_evidence and evidence_ref and result.get("evidence_ref") == evidence_ref:
        result = json.loads(read_evidence(evidence_ref))
    if result.get("provider") != "tavily":
        return result
    facts = {key: value for key, value in result.items() if key != "usage"}
    facts["evidence"] = [
        {key: value for key, value in item.items() if key != "retrieved_at"}
        for item in result.get("evidence", [])
    ]
    return facts


class TavilyClient:
    def __init__(self, config, *, client=None):
        if not 0 < config.tavily_timeout < 20:
            raise ValueError("TAVILY_TIMEOUT 需大于 0 且小于普通工具的 20 秒时限")
        self.config = config
        self.client = client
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
                if name in WEB_TOOL_NAMES:
                    if name in selected:
                        raise ValueError("工具名冲突")
                    validator = validators.validator_for(definition.inputSchema)
                    validator.check_schema(definition.inputSchema)
                    selected[name] = (definition, validator(definition.inputSchema))
            if set(selected) != WEB_TOOL_NAMES:
                raise ValueError("远程服务未提供所需工具")
            self.definitions = selected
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
