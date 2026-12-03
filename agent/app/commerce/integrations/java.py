"""受限 Java 工具适配器：Bearer 只在请求内存中流转，不进入提示词、会话或日志。"""

from contextvars import ContextVar
import re
import httpx
from ..errors import BusinessError
from ..governance.execution import TRACE_ID
from ..governance.tracing import observation
from ..tools.context import TOOL_CALL_ID




# 每个 HTTP 请求自己的响应头容器，令牌不进入图状态或工具结果。
renewal_headers = ContextVar("shop_renewal_headers", default=None)


def order_id(value: str) -> str:
    if (
        not re.fullmatch(r"[1-9][0-9]{0,18}", str(value))
        or int(value) > 9223372036854775807
    ):
        raise BusinessError("INVALID_ID", "订单号格式不正确")
    return str(value)


class JavaGateway:
    def __init__(self, base_url, token, transport=None):
        self.client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": token},
            timeout=15,
            transport=transport,
        )

    async def close(self):
        await self.client.aclose()

    async def request(self, method, path, body=None):
        with observation("java.request", input={"method": method, "path": path, "body": body},
                         metadata={"run_id": TRACE_ID.get(), "tool_call_id": TOOL_CALL_ID.get()}) as span:
            result = await self._request(method, path, body)
            if span:
                span.update(output=result)
            return result

    async def _request(self, method, path, body=None):
        headers = {}
        if TRACE_ID.get(): headers["X-Request-Id"] = TRACE_ID.get()
        try:
            response = await self.client.request(
                method, path, json=body, headers=headers
            )
        except httpx.HTTPError:
            # 对写请求不能断言失败；返回结果未知，下一次必须携带原请求号恢复。
            raise BusinessError(
                "RESULT_UNKNOWN",
                "业务连接暂不可用；操作结果待确认，请保留当前确认卡重试",
            ) from None
        renewed = response.headers.get("X-Renewed-Token")
        if renewed and response.status_code != 401:
            self.client.headers["Authorization"] = f"Bearer {renewed}"
            outgoing = renewal_headers.get()
            if outgoing is not None:
                outgoing["X-Renewed-Token"] = renewed
                outgoing["Cache-Control"] = "no-store"
        if response.status_code == 401:
            raise BusinessError("UNAUTHORIZED", "登录已过期，请重新登录")
        if response.status_code == 429:
            raise BusinessError("RATE_LIMITED", "请求较多，请稍后使用原确认卡重试；请求号已保留")
        if response.status_code >= 500:
            raise BusinessError(
                "RESULT_UNKNOWN", "业务服务暂不可用，请使用当前确认卡重试"
            )
        if not response.is_success:
            raise BusinessError("REQUEST_REJECTED", "业务接口拒绝了本次请求")
        data = response.json()
        if data.get("code") != "OK":
            raise BusinessError(
                data.get("code", "BUSINESS_ERROR"), data.get("message", "操作未完成")
            )
        return data["data"]

    async def me(self):
        return await self.request("GET", "/api/shop/me")

    async def quote(self, draft):
        return await self.request("POST", "/api/shop/quotes", draft)

    async def place(self, quote):
        from urllib.parse import quote as encode_path
        saved = await self.request("GET", "/api/shop/order-requests/" + encode_path(quote["quoteId"], safe=""))
        if saved:
            return saved
        return await self.request("POST", "/api/shop/orders", {
            "quoteId": quote["quoteId"]})

    async def mine(self):
        return await self.request("GET", "/api/shop/orders")

    async def detail(self, identifier):
        return await self.request("GET", f"/api/shop/orders/{order_id(identifier)}")

    async def timeline(self, identifier):
        return await self.request("GET", f"/api/shop/orders/{order_id(identifier)}/timeline")

    async def preview(self, identifier):
        return await self.request("GET", f"/api/shop/orders/{order_id(identifier)}/cancel-preview")

    async def cancel(self, identifier):
        # Java 以订单状态保证幂等，响应丢失后可以重发同一订单的取消请求。
        return await self.request("POST", f"/api/shop/orders/{order_id(identifier)}/cancel", {})
