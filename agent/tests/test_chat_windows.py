import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from app.commerce.persistence.evidence import ToolEvidence
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.services.chat import ChatService
from test_commerce import FakeModel, PRODUCT, QUOTE, make_client

AUTH = {"Authorization": "Bearer a"}


def test_history_lists_owned_nonempty_windows_and_recovers_archived_title(tmp_path):
    client, store, _ = make_client(tmp_path, FakeModel([AIMessage(content="收到") for _ in range(4)]))
    first, second, empty, other = [str(uuid4()) for _ in range(4)]
    url = "/shop-agent/sessions"
    assert client.get(url).status_code == 401
    for sid, text, auth in ((first, "最初聊电饭煲", AUTH), (second, "聊杯子", AUTH),
                            ("commerce-smoke-example", "联调", AUTH), (other, "别人的会话", {"Authorization": "Bearer b"})):
        assert client.post("/shop-agent/chat", json={"session_id": sid, "message": text}, headers=auth).status_code == 200
    assert client.get(f"{url}/{empty}", headers=AUTH).status_code == 200
    rows = client.get(url, headers=AUTH).json()["sessions"]
    assert [(r["id"], r["title"]) for r in rows] == [(second, "聊杯子"), (first, "最初聊电饭煲")]

    async def install_archive():
        original = [HumanMessage(content="更早的首句"), AIMessage(content="已经记下")]
        ref = ToolEvidence(store).save("1001", first, {"messages": messages_to_dict(original), "previous_ref": None})
        async with open_conversation(FakeModel(), [], [], store, "1001", first) as chat:
            await chat.graph.aupdate_state(chat.config, {"history_archives": [ref]}, as_node="model")
    asyncio.run(install_archive())
    current = client.get(url, headers=AUTH).json()["sessions"]
    assert current[0]["id"] == first and current[0]["title"] == "更早的首句"
    assert client.get(f"{url}/{first}", headers=AUTH).json()["messages"][0]["text"] == "更早的首句"


def test_cards_are_bound_to_turn_and_use_current_business_status(tmp_path):
    client, store, _ = make_client(tmp_path)
    sid = "session-test"
    card = store.prepare("1001", sid, "order", QUOTE, "one")
    store.status(card["id"], "1001", "REJECTED")
    chat = ChatService(client.app.state.runtime)
    earlier = [HumanMessage(content="选个电饭煲"),
               ToolMessage(name="product_search_tool", content=json.dumps({"products": [PRODUCT]}), tool_call_id="p"),
               AIMessage(content="推荐这款")]
    ref = ToolEvidence(store).save("1001", sid, {"messages": messages_to_dict(earlier), "previous_ref": None})
    history = [HumanMessage(content="准备报价"),
               ToolMessage(name="ask_search_agent", content="{}", tool_call_id="q",
                           artifact={"presentation": {"agent": "trade_agent", "cards": [card]}}),
               AIMessage(content="请确认"), AIMessage(content="等你核对"),
               HumanMessage(content="谢谢"), AIMessage(content="不客气")]
    state = SimpleNamespace(values={"history_archives": [ref], "messages": history}, next=())
    rows = chat.transcript(state, "1001", sid)
    assert [r["text"] for r in rows if r.get("products")] == ["推荐这款"]
    assert [r["text"] for r in rows if r.get("actions")] == ["等你核对"]
    assert rows[-3]["actions"][0]["status"] == "REJECTED"
    assert not rows[-1].get("actions") and not rows[-1]["products"]


def test_expired_quote_is_rejected_even_with_recent_confirmation_card(tmp_path):
    client, store, gateways = make_client(tmp_path)
    card = store.prepare("1001", "session-test", "order", {**QUOTE, "expiresAt": int(time.time()*1000)-1}, "expired")
    res = client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True})
    assert res.json()["code"] == "EXPIRED" and store.get(card["id"], "1001")["status"] == "EXPIRED"
    assert not gateways["Bearer a"].calls
