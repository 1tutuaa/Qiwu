"""从买家原话、真实 SSE 卡片到 decision 回执验证取消边界。Java 只在确认步骤被写入。"""
import json
import pytest
from langchain_core.messages import AIMessage
from test_commerce import make_client, FakeModel, QUOTE
from test_sse import frames


AUTH = {"Authorization": "Bearer a"}
SESSION = "cancel-workflow"
ORDER = "123456789012345678"


class IntentModel(FakeModel):
    def __init__(self, intent, target=ORDER):
        super().__init__([AIMessage(content="已为您操作取消订单，库存已自动释放。")])
        self.intent, self.target = intent, target

    async def cancellation_intent(self, messages):
        return AIMessage(content=json.dumps({"intent": self.intent, "orderId": self.target, "wantsRules": False}))


def chat(client, message):
    response = client.post("/shop-agent/chat/stream", headers=AUTH, json={"session_id": SESSION, "message": message})
    events = frames(response.text)
    assert events[-1][0] == "done", events[-1]
    return events, events[-1][1]


def test_referenced_order_prepares_once_then_waits_for_click(tmp_path):
    client, store, gateways = make_client(tmp_path, IntentModel("prepare"))
    order_card = store.prepare("1001", SESSION, "order", QUOTE)
    decide = lambda key: client.post(f"/shop-agent/actions/{key}/decision", headers=AUTH, json={"approved": True})
    assert decide(order_card["id"]).json()["result"]["orderId"] == ORDER
    gateway = gateways["Bearer a"]
    writes = []
    async def cancel(target):
        writes.append(target)
        return {"orderId": target, "status": "CANCELLED"}
    gateway.cancel = cancel
    events, reply = chat(client, "算了我不想要了，帮我去掉这个订单吧")
    card, = reply["pending_actions"]
    assert not writes and card["kind"] == "cancel" and card["payload"]["orderId"] == ORDER
    assert [s["tool"] for s in reply["steps"]] == ["prepare_cancel"]
    assert "确认取消" in reply["text"] and not any("已为您操作取消" in str(e) for e in events)
    for _ in range(2):
        assert decide(card["id"]).json()["result"]["status"] == "CANCELLED"
    assert writes == [ORDER]
    history = client.get(f"/shop-agent/sessions/{SESSION}", headers=AUTH).json()
    assert "已取消" in history["messages"][-1]["text"]


@pytest.mark.parametrize("intent, text", [
    ("prepare", "取消这笔订单"), ("keep", "这笔订单不要取消"), ("other", "取消规则是什么？"),
])
def test_unknown_order_refusal_and_policy_cannot_generate_a_receipt(tmp_path, intent, text):
    client, store, _ = make_client(tmp_path, IntentModel(intent))
    events, reply = chat(client, text)
    assert not store.pending(SESSION, "1001")
    assert not any("已为您操作取消" in str(e) for e in events)
    if intent == "prepare":
        assert "订单编号" in reply["text"]


def test_paid_order_does_not_get_card_and_mismatched_ack_is_retryable(tmp_path):
    client, store, gateways = make_client(tmp_path, IntentModel("prepare"))
    gateway = gateways["Bearer a"]
    async def preview(target):
        return {"allowed": False, "status": "PAID", "orderId": target}
    gateway.preview = preview
    _, reply = chat(client, f"帮我取消订单{ORDER}")
    assert "已付款" in reply["text"] and not reply["pending_actions"]
    card = store.prepare("1001", SESSION, "cancel", {"orderId": ORDER, "preview": {"allowed": True}})
    async def wrong_ack(target):
        return {"orderId": "987654321", "status": "CANCELLED"}
    gateway.cancel = wrong_ack
    response = client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True})
    assert response.json()["code"] == "RESULT_UNKNOWN" and store.get(card["id"], "1001")["status"] == "RETRY"
