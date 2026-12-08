"""商城边界契约：模型准备与用户执行分离、身份隔离、回执丢失恢复及规则版本检索。"""

import json
import time
import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.commerce.config import Config, ROOT

TEST_CATALOG = ROOT / "tests/fixtures/legacy-shop/products.json"
from app.commerce.catalog.search import ProductSearch
from app.commerce.integrations.java import JavaGateway, order_id
from app.commerce.errors import BusinessError
from app.commerce.tools.schemas import OrderDraft
from app.commerce.graph.builder import build_graph
from app.commerce.tools.registry import build_tools
from app.commerce.rag.index import KnowledgeIndex
from app.commerce.bootstrap import create_app
from app.commerce.persistence.store import Store

DRAFT = {"items": [{"skuId": "SKU1001W", "quantity": 1}], "address": "测试收货地址一号楼"}
QUOTE = {"quoteId": "q1", "expiresAt": 2100000000000,
         "address": DRAFT["address"], "totalCents": 23900,
         "items": [{"productId": "P1001", "skuId": "SKU1001W", "title": "小满电饭煲", "specification": "白色", "priceCents": 23900, "quantity": 1}]}
PRODUCT = {"productId": "P1001", "skuId": "SKU1001W", "title": "小满电饭煲", "description": "小厨房电饭煲", "category": "KITCHEN", "specification": "白色", "priceCents": 23900, "available": 10}


def trade_dispatch():
    return AIMessage(content="", tool_calls=[{"id":"delegate-trade", "name":"ask_trade_agent",
        "args":{"demands":"核对所选 SKU 并准备用户要求的确认卡。"}}])


def expert_done():
    return AIMessage(content="已核对工具结果，请返回用户确认。")


class FakeModel:
    def __init__(self, answers=None):
        self.answers = list(answers or [AIMessage(content="你好")])

    async def reply(self, messages, tools):
        return self.answers.pop(0)

    async def cancellation_intent(self, messages):
        return AIMessage(content='{"intent":"other","orderId":"","wantsRules":false}')

    async def close(self):
        pass


class FakeGateway:
    def __init__(self, owner="1001"):
        self.owner = owner
        self.calls = []
        self.fail_once = False
        self.placed = {}

    async def me(self):
        return {"userId": self.owner}

    async def close(self):
        pass

    async def place(self, payload):
        key = payload["quoteId"]
        self.calls.append(key)
        self.placed.setdefault(
            key, {"orderId": "123456789012345678", "status": "PENDING_PAYMENT"}
        )
        if self.fail_once:
            self.fail_once = False
            raise BusinessError("RESULT_UNKNOWN", "回执丢失")
        return self.placed[key]

    async def cancel(self, identifier):
        return {"orderId": identifier, "status": "CANCELLED"}

    async def detail(self, identifier):
        return {"orderId": identifier, "status": "PENDING_PAYMENT"}

    async def quote(self, draft):
        return QUOTE

    async def products(self, category="ALL", max_price=None):
        return [PRODUCT]

    async def search_products(self, **params):
        return {"products":[PRODUCT],"nextCursor":None}

    async def product(self, sku):
        if sku != PRODUCT["skuId"]: raise BusinessError("PRODUCT_UNAVAILABLE", "商品不存在")
        return PRODUCT

    async def preview(self, identifier):
        return {"allowed": True, "orderId": identifier}


def make_client(tmp_path, model=None):
    config = Config(data_dir=tmp_path, product_catalog=TEST_CATALOG, knowledge_dir=TEST_CATALOG.parent / "knowledge")
    index = KnowledgeIndex(config)
    gateways = {"Bearer a": FakeGateway(), "Bearer b": FakeGateway("2001")}
    app = create_app(config, model or FakeModel(), index, lambda token: gateways[token])
    # 恢复类测试使用已经搜索过商品的会话；未检索 SKU 的拒绝在独立测试中验证。
    from app.commerce.persistence.catalog import CatalogEvidence
    evidence = CatalogEvidence(app.state.store)
    for session in ("session-test", "checkpoint-test", "stream-test"):
        evidence.remember("1001", session, [PRODUCT])
    return TestClient(app), app.state.store, gateways


def test_authentication_required(tmp_path):
    client, _, _ = make_client(tmp_path)
    assert (
        client.post(
            "/shop-agent/chat",
            json={"session_id": "session-test", "message": "你好"},
        ).status_code
        == 401
    )


def test_agent_returns_java_renewal_on_json_and_stream(tmp_path):
    client, _, _ = make_client(tmp_path)
    def java(request):
        if request.headers["Authorization"] != "Bearer valid":
            return httpx.Response(401)
        return httpx.Response(200, headers={"X-Renewed-Token": "fresh"},
                              json={"code": "OK", "data": {"userId": "1001"}})
    client.app.state.runtime.gateway_factory = lambda auth: JavaGateway(
        "http://java", auth, httpx.MockTransport(java))
    headers = {"Authorization": "Bearer valid"}
    with client:
        listing = client.get("/shop-agent/sessions", headers=headers)
        stream = client.post("/shop-agent/chat/stream", headers=headers,
                             json={"session_id": "stream-test", "message": "你好"})
        for response in (listing, stream):
            assert response.status_code == 200
            assert response.headers["X-Renewed-Token"] == "fresh"
            assert "fresh" not in response.text
        expired = client.get("/shop-agent/sessions", headers={"Authorization": "Bearer expired"})
        assert expired.status_code == 401
        assert "X-Renewed-Token" not in expired.headers


def test_session_owner_is_enforced(tmp_path):
    client, _, _ = make_client(tmp_path)
    assert (
        client.get(
            "/shop-agent/sessions/session-test",
            headers={"Authorization": "Bearer a"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/shop-agent/sessions/session-test",
            headers={"Authorization": "Bearer b"},
        ).status_code
        == 403
    )


def test_prepare_does_not_publish_and_confirmation_is_idempotent(tmp_path):
    model = FakeModel(
        [
            trade_dispatch(),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t1",
                        "name": "prepare_order",
                        "args": {"draft": DRAFT},
                        "type": "tool_call",
                    }
                ],
            ),
            expert_done(), AIMessage(content="请核对确认单后点击下单。"),
        ]
    )
    client, store, gateways = make_client(tmp_path, model)
    result = client.post(
        "/shop-agent/chat",
        headers={"Authorization": "Bearer a"},
        json={"session_id": "session-test", "message": "帮我下单"},
    )
    assert result.status_code == 200, result.text
    action = result.json()["pending_actions"][0]
    assert gateways["Bearer a"].calls == []
    url = f"/shop-agent/actions/{action['id']}/decision"
    assert (
        client.post(
            url, headers={"Authorization": "Bearer b"}, json={"approved": True}
        ).status_code
        == 409
    )
    for _ in range(2):
        assert (
            client.post(
                url, headers={"Authorization": "Bearer a"}, json={"approved": True}
            ).json()["status"]
            == "DONE"
        )
    assert len(gateways["Bearer a"].calls) == 1
    assert store.get(action["id"], "1001")["payload"] == QUOTE


def test_lost_response_recovers_original_key(tmp_path):
    client, store, gateways = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    gateways["Bearer a"].fail_once = True
    url = f"/shop-agent/actions/{action['id']}/decision"
    assert (
        client.post(
            url, headers={"Authorization": "Bearer a"}, json={"approved": True}
        ).status_code
        == 409
    )
    assert store.get(action["id"], "1001")["status"] == "RETRY"
    # 结果未知时不能“撤回”掩盖可能已经提交的资金动作。
    assert (
        client.post(
            url, headers={"Authorization": "Bearer a"}, json={"approved": False}
        ).status_code
        == 409
    )
    assert (
        client.post(
            url, headers={"Authorization": "Bearer a"}, json={"approved": True}
        ).json()["status"]
        == "DONE"
    )
    assert gateways["Bearer a"].calls == [QUOTE["quoteId"], QUOTE["quoteId"]]
    assert len(gateways["Bearer a"].placed) == 1


def test_action_restores_after_process_restart(tmp_path):
    _, store, _ = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    client, _, gateways = make_client(tmp_path)
    response = client.post(
        f"/shop-agent/actions/{action['id']}/decision",
        headers={"Authorization": "Bearer a"},
        json={"approved": True},
    )
    assert response.json()["status"] == "DONE"
    assert gateways["Bearer a"].calls == [QUOTE["quoteId"]]


def test_expired_action_cannot_execute(tmp_path):
    client, store, gateways = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    with store.db() as db:
        db.execute("UPDATE actions SET created=?", (time.time() - 1900,))
    response = client.post(
        f"/shop-agent/actions/{action['id']}/decision",
        headers={"Authorization": "Bearer a"},
        json={"approved": True},
    )
    assert response.json()["code"] == "EXPIRED"
    assert gateways["Bearer a"].calls == []


def test_rejected_action_stays_rejected(tmp_path):
    client, store, gateways = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    url = f"/shop-agent/actions/{action['id']}/decision"
    client.post(url, headers={"Authorization": "Bearer a"}, json={"approved": False})
    assert (
        client.post(
            url, headers={"Authorization": "Bearer a"}, json={"approved": True}
        ).json()["status"]
        == "REJECTED"
    )
    assert gateways["Bearer a"].calls == []


def test_confirm_payload_cannot_be_changed(tmp_path):
    client, store, gateways = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    assert (
        client.post(
            f"/shop-agent/actions/{action['id']}/decision",
            headers={"Authorization": "Bearer a"},
            json={"approved": True, "rewardCents": 1},
        ).status_code
        == 422
    )
    assert gateways["Bearer a"].calls == []


@pytest.mark.parametrize(
    "identifier", ["../wallet", "0", "1?x=1", "9999999999999999999"]
)
def test_order_ids_cannot_inject_paths(identifier):
    with pytest.raises(BusinessError):
        order_id(identifier)


@pytest.mark.asyncio
async def test_gateway_forwards_identity_and_keeps_large_ids():
    async def handler(request):
        assert request.headers["Authorization"] == "Bearer valid-token"
        return httpx.Response(
            200, json={"code": "OK", "data": {"userId": "123456789012345678"}}
        )

    gateway = JavaGateway(
        "http://java", "Bearer valid-token", httpx.MockTransport(handler)
    )
    assert (await gateway.me())["userId"] == "123456789012345678"
    await gateway.close()


@pytest.mark.asyncio
async def test_rag_filters_versions_and_keeps_cancellation_exception(tmp_path):
    index = KnowledgeIndex(Config(data_dir=tmp_path))
    result = await index.search("未付款订单取消规则", "KITCHEN", "shop-v1")
    assert result["retrieval_mode"] == "keyword_fallback"
    assert result["evidence"]
    assert all("shop-v1" in x["versions"] for x in result["evidence"])
    assert any("仅待付款订单" in x["content"] for x in result["evidence"])
    assert (await index.search("取消", policy_version="unknown"))["unanswerable"]
    assert (await index.search("zxqvty123"))["unanswerable"]


@pytest.mark.asyncio
async def test_rag_receives_category_and_policy_version(tmp_path):
    class RecordingKnowledge:
        async def search(self, query, category, version):
            assert version == "shop-v1"
            assert category == "KITCHEN"
            return {"evidence": []}

    store = Store(tmp_path / "test.db")
    tools = build_tools(FakeGateway(), RecordingKnowledge(), store, "1001", "session-test", [], catalog=ProductSearch(Config(product_catalog=TEST_CATALOG)))
    selected = next(t for t in tools if t.name == "search_shopping_knowledge")
    assert await selected.ainvoke({"query": "取消", "category": "KITCHEN"}) == {
        "evidence": []
    }


def test_invalid_order_draft_rejected():
    for patch in [{"items": []}, {"items": [{"skuId": "x", "quantity": 1.5}]},
                  {"items": [{"skuId": "x", "quantity": 0}]}, {"address": "短"}, {"totalCents": 1}]:
        with pytest.raises(ValueError):
            OrderDraft.model_validate({**DRAFT, **patch})


def test_sources_restore_with_saved_history():
    from app.commerce.services.presentation import visible_history

    evidence = {"id": "rule:1", "title": "取消规则", "content": "完整条款"}
    history = [
        HumanMessage(content="能取消吗"),
        ToolMessage(
            content=json.dumps({"evidence": [evidence]}),
            tool_call_id="t1",
            name="search_shopping_knowledge",
        ),
        AIMessage(content="请看规则"),
    ]
    restored = visible_history(history)
    assert restored[-1]["sources"] == [evidence]
    assert restored[-1]["steps"][0]["tool"] == "search_shopping_knowledge"


@pytest.mark.asyncio
async def test_vector_index_and_version_filter_with_deterministic_embedding(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    class FakeEmbeddingClient:
        def __init__(self, **kwargs):
            self.embeddings = self

        async def create(self, model, input):
            # 确定性夹具只验证真实 Qdrant 链路与过滤，不能用来证明外部模型检索质量。
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        index=i,
                        embedding=[
                            1.0,
                            float("取消" in text),
                            float("电饭煲" in text),
                            0.1,
                        ],
                    )
                    for i, text in enumerate(input)
                ]
            )

        async def close(self):
            pass

    monkeypatch.setattr("app.infrastructure.retrieval.vector.AsyncOpenAI", FakeEmbeddingClient)
    index = KnowledgeIndex(
        Config(data_dir=tmp_path, embedding_model="test", embedding_key="test")
    )
    await index.start()
    assert index.mode == "hybrid"
    result = await index.search("取消退款", "KITCHEN", "shop-v1")
    assert result["retrieval_mode"] == "hybrid"
    assert result["evidence"] and all(
        "shop-v1" in p["versions"] for p in result["evidence"]
    )
    await index.close()


@pytest.mark.asyncio
async def test_unsearched_sku_and_cross_session_evidence_cannot_prepare(tmp_path):
    from app.commerce.persistence.catalog import CatalogEvidence
    store = Store(tmp_path / "evidence.db")
    evidence = CatalogEvidence(store)
    evidence.remember("1001", "other-session", [PRODUCT])
    tools = build_tools(FakeGateway(), None, store, "1001", "new-session", [], catalog=ProductSearch(Config(product_catalog=TEST_CATALOG)))
    prepare = next(t for t in tools if t.name == "prepare_order")
    with pytest.raises(BusinessError, match="请先搜索"):
        await prepare.ainvoke({"draft": DRAFT})
    evidence.remember("2001", "new-session", [PRODUCT])
    with pytest.raises(BusinessError):
        await prepare.ainvoke({"draft": DRAFT})
    search = next(t for t in tools if t.name == "product_search_tool")
    assert "SKU1001W" in {p["skuId"] for p in (await search.ainvoke({"query": "电饭煲"}))["products"]}
    card = (await prepare.ainvoke({"draft": DRAFT}))["pending_action"]
    assert card["payload"] == QUOTE
    assert not any(t.name in {"pay", "confirm_order", "execute_order"} for t in tools)


def test_product_cards_stream_and_restore_from_checkpoint(tmp_path):
    model = FakeModel([AIMessage(content="", tool_calls=[{"id":"s1", "name":"product_search_tool", "args":{"query":"电饭煲"}, "type":"tool_call"}]), AIMessage(content="这款适合小厨房")])
    client, _, _ = make_client(tmp_path, model)
    response = client.post("/shop-agent/chat/stream", headers={"Authorization":"Bearer a"}, json={"session_id":"catalog-session", "message":"找电饭煲"})
    assert "event: products" in response.text
    restored = client.get("/shop-agent/sessions/catalog-session", headers={"Authorization":"Bearer a"}).json()
    assert {p["skuId"] for p in restored["messages"][-1]["products"]} == {"SKU1001W", "SKU1001G"}


def test_decision_requires_real_boolean(tmp_path):
    client, store, gateways = make_client(tmp_path)
    action = store.prepare("1001", "session-test", "order", QUOTE)
    for value in ["yes", "true", 1]:
        result = client.post(f"/shop-agent/actions/{action['id']}/decision", headers={"Authorization":"Bearer a"}, json={"approved": value})
        assert result.status_code == 422
    assert gateways["Bearer a"].calls == []
