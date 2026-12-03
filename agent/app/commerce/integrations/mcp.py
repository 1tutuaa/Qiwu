"""通过官方 SDK 连接远程 MCP。HTTP 连接池共享，每次操作有独立协议会话。"""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ..errors import BusinessError


def connection_error(error):
    """SDK 的后台任务可能把异常包在 ExceptionGroup 中，只向调用方返回稳定错误码。"""
    errors = [error]
    while errors:
        current = errors.pop()
        if isinstance(current, BaseExceptionGroup):
            errors.extend(current.exceptions)
        elif isinstance(current, (TimeoutError, httpx.TimeoutException)):
            return BusinessError("MCP_TIMEOUT", "外部查询超时，请稍后重试。")
        elif isinstance(current, httpx.HTTPStatusError):
            if current.response.status_code in {401, 403}:
                return BusinessError("MCP_AUTH_FAILED", "外部搜索服务鉴权失败，请检查服务配置。")
            if current.response.status_code in {402, 429}:
                return BusinessError("MCP_RATE_LIMITED", "外部搜索额度不足或请求过于频繁，请稍后重试。")
    return BusinessError("MCP_UNAVAILABLE", "外部搜索服务暂时无法连接。")


class McpClient:
    def __init__(self, url, key, timeout, *, transport=None):
        self.url = url
        self.timeout = timeout
        self.http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        )

    @asynccontextmanager
    async def session(self):
        # 协议会话始终在同一个异步任务内打开和关闭，避免 SDK 的取消作用域跨任务退出。
        # 并行工具各用自己的会话，复用底层 HTTP 连接池。
        try:
            async with asyncio.timeout(self.timeout):
                async with streamable_http_client(self.url, http_client=self.http) as (reader, writer, _):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=self.timeout)) as session:
                        await session.initialize()
                        yield session
        except BusinessError:
            raise
        except Exception as error:
            raise connection_error(error) from None

    async def list_tools(self):
        async with self.session() as session:
            tools, cursors = [], set()
            cursor = None
            while True:
                page = await session.list_tools(cursor=cursor)
                tools.extend(page.tools)
                cursor = page.nextCursor
                if cursor is None:
                    return tools
                if cursor in cursors:
                    raise BusinessError("MCP_PROTOCOL_ERROR", "外部工具目录分页异常。")
                cursors.add(cursor)

    async def call_tool(self, name, arguments):
        async with self.session() as session:
            return await session.call_tool(name, arguments)

    async def close(self):
        await self.http.aclose()
