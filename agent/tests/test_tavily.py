"""覆盖真实 MCP SDK 握手、并行调用，以及商城 HTTP/SSE 的来源展示和角色分配。"""
import asyncio
import json

import httpx
import pytest
from langchain_core.messages import AIMessage
from mcp.types import CallToolResult, TextContent

from app.commerce.config import Config
from app.commerce.errors import BusinessError
from app.commerce.integrations.mcp import McpClient
from app.commerce.governance.loop import observe
from app.commerce.integrations.tavily import TavilyClient, web_evidence
from app.commerce.tools.web_search import build_web_tools
from test_commerce import make_client
from test_expert_workflow import ScriptedModel, call, invoke, assign, AUTH


class TavilyServer:
    """HTTP 协议测试替身。SDK 照常完成握手、工具发现、JSON-RPC 调用和会话关闭。"""
    def __init__(self):
        self.calls = []
        self.status = 200
        self.delay = 0
        self.active = 0
        self.peak = 0

    async def __call__(self, request):
        assert request.headers["authorization"] == "Bearer test-key"
        assert "test-key" not in str(request.url)
        if request.method != "POST":
            return httpx.Response(405)
        payload = json.loads(request.content)
        if "id" not in payload:
            return httpx.Response(202)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "redacted"})
        method = payload["method"]
        if method == "initialize":
            result = {"protocolVersion": payload["params"]["protocolVersion"],
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "test-tavily", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [
                {"name": "tavily-search", "description": "Search", "inputSchema": {
                    "type": "object", "properties": {"query": {"type": "string"}, "max_results": {"type": "integer"},
                    "search_depth": {"type": "string"}, "include_raw_content": {"type": "boolean"}}, "required": ["query"]}},
                {"name": "tavily-extract", "description": "Extract", "inputSchema": {
                    "type": "object", "properties": {"urls": {"type": "array", "items": {"type": "string"}}}, "required": ["urls"]}},
                {"name": "tavily-crawl", "description": "Crawl", "inputSchema": {"type": "object"}},
            ]}
        else:
            assert method == "tools/call"
            self.calls.append(payload["params"])
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                await asyncio.sleep(self.delay)
            finally:
                self.active -= 1
            extract = payload["params"]["name"] == "tavily-extract"
            content = "清洁方式需核对厂商说明。" if not extract else "测试说明书全文。请使用软布清洁，机洗适用性以对应型号说明为准。" * 350
            data = {"results": [{"url": "https://example.com/manual", "title": "合成测试说明书",
                                 "raw_content" if extract else "content": content}], "usage": {"credits": 1}}
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": False}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})


def connected(server, timeout=2):
    config = Config(tavily_api_key="test-key", tavily_timeout=timeout)
    client = McpClient(config.tavily_mcp_url, "test-key", timeout, transport=httpx.MockTransport(server))
    return TavilyClient(config, client=client)


@pytest.mark.asyncio
async def test_mcp_discovery_parallel_calls_and_error_recovery():
    server = TavilyServer()
    tavily = connected(server)
    try:
        await tavily.start()
        web_tools = build_web_tools(tavily)
        assert tavily.status == "ready"
        assert {t.name for t in web_tools} == {"tavily_search", "tavily_extract"}
        server.delay = .03
        results = await asyncio.gather(*[web_tools[0].ainvoke({"query": "清洁方法"}) for _ in range(2)])
        assert server.peak == 2
        assert results[0]["evidence"][0]["source"] == "https://example.com/manual"
        assert server.calls[0]["arguments"]["max_results"] == 5
        assert results[0]["usage"]["credits"] == 1
        server.status = 429
        with pytest.raises(BusinessError, match="频繁"):
            await web_tools[0].ainvoke({"query": "清洁方法"})
        server.status = 200
        assert (await web_tools[0].ainvoke({"query": "清洁方法"}))["evidence"]
        with pytest.raises(BusinessError, match="HTTP"):
            await web_tools[1].ainvoke({"urls": ["javascript:alert(1)"]})
    finally:
        await tavily.close()
    assert tavily.client.http.is_closed


@pytest.mark.asyncio
async def test_timeout_and_startup_failure_are_bounded():
    server = TavilyServer()
    tavily = connected(server, timeout=.2)
    try:
        await tavily.start()
        web_tools = build_web_tools(tavily)
        server.delay = 1
        with pytest.raises(BusinessError):
            await web_tools[0].ainvoke({"query": "测试超时"})
        server.delay = 0
        assert (await web_tools[0].ainvoke({"query": "恢复"}))["evidence"]
    finally:
        await tavily.close()
    server.status = 401
    failed = connected(server)
    try:
        await failed.start()
        assert failed.status == "MCP_AUTH_FAILED" and build_web_tools(failed) == []
    finally:
        await failed.close()
    disabled = TavilyClient(Config())
    await disabled.start()
    assert disabled.status == "not_configured" and disabled.client is None


def test_structured_results_and_invalid_responses():
    data = {"results": [{"url": "https://example.com/a", "content": "正文"}], "failed_results": [{"url": "https://example.com/b"}]}
    result = web_evidence(CallToolResult(content=[], structuredContent=data))
    assert result["partial"] and result["evidence"][0]["versions"] == []
    with pytest.raises(BusinessError):
        web_evidence(CallToolResult(content=[TextContent(type="text", text="包含私密信息的报错")], isError=True))
    with pytest.raises(ValueError):
        web_evidence(CallToolResult(content=[], structuredContent={"results": [{"url": "javascript:bad", "content": "正文"}]}))


def test_repeated_web_results_ignore_fetch_time_and_usage():
    history = []
    for number in range(3):
        result = {"provider": "tavily", "usage": {"credits": number},
                  "evidence": [{"source": "https://example.com", "content": "相同内容", "retrieved_at": str(number)}]}
        history, stalled = observe(history, "tavily_search", {"query": "清洁"}, result)
        assert stalled == (number == 2)
        assert result["evidence"][0]["retrieved_at"] == str(number)
    result["evidence"][0]["content"] = "新资料"
    _, stalled = observe(history, "tavily_search", {"query": "清洁"}, result)
    assert not stalled


def test_http_and_sse_keep_web_sources_and_evidence(tmp_path):
    model = ScriptedModel([
        invoke(call("tavily_search", {"query": "杯子清洁说明"}, "search")),
        invoke(call("tavily_extract", {"urls": ["https://example.com/manual"]}, "extract")),
        AIMessage(content="请按说明书清洁。"),
        invoke(assign("search_agent", "联网查清洁说明", "expert")),
        invoke(call("tavily_search", {"query": "清洁说明"}, "expert-search")),
        AIMessage(content="已查到清洁资料。"),
        AIMessage(content="请参考查到的说明。"),
        invoke(assign("trade_agent", "查订单", "trade")),
        AIMessage(content="请提供订单号。"),
        AIMessage(content="请提供订单号。"),
    ])
    client, store, _ = make_client(tmp_path, model)
    server = TavilyServer()
    client.app.state.runtime.tavily = connected(server)
    with client:
        health = client.get("/shop-agent/health").json()
        assert health["external_search"]["status"] == "ready"
        response = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": "mcp-web-test", "message": "联网查杯子清洁说明"})
        assert response.status_code == 200
        assert response.json()["sources"][0]["source_type"] == "web"
        assert len(response.json()["sources"][0]["content"]) <= 500
        with store.db() as db:
            payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM tool_evidence WHERE session='mcp-web-test'")]
        assert any(len(p.get("evidence", [{}])[0].get("content", "")) > 6000 for p in payloads)
        text = client.post("/shop-agent/chat/stream", headers=AUTH, json={"session_id": "mcp-web-test", "message": "请搜索专家联网查清洁说明"}).text
        assert "event: done" in text and "event: error" not in text
        restored = client.get("/shop-agent/sessions/mcp-web-test", headers=AUTH).json()
        assert restored["messages"][-1]["sources"][0]["source"] == "https://example.com/manual"
        assert {"tavily_search", "tavily_extract"} <= model.seen[0][1]
        assert {"tavily_search", "tavily_extract"} <= model.seen[4][1]
        client.post("/shop-agent/chat", headers=AUTH, json={"session_id": "mcp-trade-test", "message": "查我的订单"})
        assert "tavily_search" not in model.seen[8][1]
        with store.db() as db:
            assert db.execute("SELECT count(*) FROM run_events WHERE name='tavily_search' AND status='ok'").fetchone()[0] == 2


def test_repeated_long_web_pages_stop_through_normal_graph(tmp_path):
    model = ScriptedModel([
        invoke(call("tavily_extract", {"urls": ["https://example.com/manual"]}, f"extract-{number}"))
        for number in range(3)
    ])
    client, _, _ = make_client(tmp_path, model)
    client.app.state.runtime.tavily = connected(TavilyServer())
    with client:
        response = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": "web-repeat", "message": "读取说明书"})
    assert response.status_code == 200
    assert "重复查询" in response.json()["text"]
    assert len(model.seen) == 3
