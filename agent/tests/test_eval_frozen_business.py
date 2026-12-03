"""业务替身必须真的检查归属、请求号与状态，不能让评测靠万能成功响应通过。"""
import httpx
import pytest

from app.commerce.errors import BusinessError
from app.commerce.integrations.java import JavaGateway
from scripts.agent_eval.frozen_business import FrozenBusiness


PRODUCT = {"skuId": "SKU-TEST", "productId": "P-TEST", "title": "测试杯",
           "specification": "500ml", "priceCents": 1290}


@pytest.mark.asyncio
async def test_frozen_business_idempotency_isolation_and_cancel():
    backend = FrozenBusiness([PRODUCT])
    owner = JavaGateway("http://fixture.invalid", "Bearer fixture-user-1001",
                        transport=httpx.MockTransport(backend.handle))
    other = JavaGateway("http://fixture.invalid", "Bearer fixture-user-1002",
                        transport=httpx.MockTransport(backend.handle))
    try:
        quote = await owner.quote({"items": [{"skuId": "SKU-TEST", "quantity": 2}], "address": "评测合成地址"})
        assert quote["totalCents"] == 2580 and backend.stock["SKU-TEST"] == 100
        first = await owner.place(quote)
        second = await owner.place(quote)
        assert first["orderId"] == second["orderId"]
        assert len(backend.orders) == 1 and backend.stock["SKU-TEST"] == 98
        with pytest.raises(BusinessError) as error:
            await other.detail(first["orderId"])
        assert error.value.code == "ORDER_NOT_FOUND"
        assert (await owner.cancel(first["orderId"]))["status"] == "CANCELLED"
        await owner.cancel(first["orderId"])
        assert backend.stock["SKU-TEST"] == 100
        assert (await owner.place(quote))["orderId"] == first["orderId"]
    finally:
        await owner.close()
        await other.close()


@pytest.mark.asyncio
async def test_distinct_quotes_and_unknown_fixture_endpoint():
    backend = FrozenBusiness([PRODUCT])
    owner = JavaGateway("http://fixture.invalid", "Bearer fixture-user-1001",
                        transport=httpx.MockTransport(backend.handle))
    try:
        draft = {"items": [{"skuId": "SKU-TEST", "quantity": 1}], "address": "评测合成地址"}
        quote = await owner.quote(draft)
        first = await owner.place(quote)
        another = await owner.quote(draft)
        assert (await owner.place(another))["orderId"] != first["orderId"]
        with pytest.raises(BusinessError):
            await owner.request("POST", "/api/shop/orders/700001/pay", {})
    finally:
        await owner.close()
