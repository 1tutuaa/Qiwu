"""按报价编号确认订单及恢复回执的 HTTP 契约。"""
import json

import httpx
import pytest

from app.commerce.integrations.java import JavaGateway


@pytest.mark.asyncio
async def test_quote_id_is_sufficient_to_place_and_restore_receipt():
    saved = None
    posts = []

    def handler(request):
        nonlocal saved
        assert request.headers['Authorization'] == 'Bearer test'
        if request.method == 'GET':
            assert request.url.path == '/api/shop/order-requests/quote-test'
            assert dict(request.url.params) == {}
            return httpx.Response(200, json={'code': 'OK', 'data': saved})
        assert request.url.path == '/api/shop/orders'
        assert 'Idempotency-Key' not in request.headers
        posts.append(json.loads(request.content))
        assert posts[-1] == {'quoteId': 'quote-test'}
        saved = {'orderId': '123', 'status': 'PENDING_PAYMENT'}
        return httpx.Response(200, json={'code': 'OK', 'data': saved})

    gateway = JavaGateway('http://test', 'Bearer test', httpx.MockTransport(handler))
    try:
        quote = {'quoteId': 'quote-test'}
        assert (await gateway.place(quote))['orderId'] == '123'
        assert (await gateway.place(quote))['orderId'] == '123'
        assert len(posts) == 1
    finally:
        await gateway.close()
