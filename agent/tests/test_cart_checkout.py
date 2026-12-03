"""页面与导购共用购物袋报价，不创建真实订单。"""
import uuid
import pytest
from langchain_core.messages import AIMessage
from test_commerce import DRAFT, make_client
from test_expert_workflow import AUTH, SESSION, call, invoke, ScriptedModel

@pytest.mark.parametrize("page_first", [False, True])
def test_cart_checkout_shared_in_both_directions(tmp_path, page_first):
    model = ScriptedModel([invoke(call("prepare_cart_order", {"address": DRAFT["address"]}, "cart-tool")),
                           AIMessage(content="请核对确认卡")])
    client, store, gateways = make_client(tmp_path, model)
    revision = str(uuid.uuid4())
    cart = {"revision": revision, "items": DRAFT["items"]}
    data = {"session_id": SESSION, "cart": cart}

    def page_quote():
        response = client.post("/shop-agent/cart/quote", headers=AUTH, json={**data, "address": DRAFT["address"]})
        assert response.is_success
        return response.json()

    first = page_quote() if page_first else None
    response = client.post("/shop-agent/chat", headers=AUTH, json={
        **data, "session_id": "other-window", "message": "按购物袋结算，地址是" + DRAFT["address"]})
    assert response.is_success
    chat_card, = response.json()["messages"][-1]["actions"]
    card = first or page_quote()
    assert card["id"] == chat_card["id"]
    assert card["payload"]["items"] == chat_card["payload"]["items"]
    assert client.get("/shop-agent/cart/" + revision, headers={"Authorization":"Bearer b"}).json()["action"] is None
    path = "/shop-agent/actions/" + card["id"] + "/decision"
    stale = client.post(path, headers=AUTH, json={"approved":True, "cart_revision":str(uuid.uuid4())})
    assert stale.json()["code"] == "CART_CHANGED"
    assert not gateways["Bearer a"].calls
    for _ in range(2):
        assert client.post(path, headers=AUTH, json={"approved":True,"cart_revision":revision}).json()["status"] == "DONE"
    assert len(gateways["Bearer a"].calls) == 1

def test_empty_bag_never_uses_previous_selection(tmp_path):
    model = ScriptedModel([invoke(call("prepare_cart_order", {"address": DRAFT["address"]}, "empty")),
                           AIMessage(content="请先加入购物袋")])
    client, store, gateways = make_client(tmp_path, model)
    result = client.post("/shop-agent/chat", headers=AUTH, json={
        "session_id": SESSION, "message":"帮我下单", "cart":{"revision":str(uuid.uuid4()),"items":[]}})
    assert result.is_success and not result.json()["pending_actions"]
    assert "EMPTY_CART" in model.seen[-1][0][-1].content

