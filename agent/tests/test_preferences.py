"""通过真实图、SQLite 和 HTTP 入口核对偏好。模型脚本只负责给出预设的工具调用。"""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.commerce.errors import BusinessError
from app.commerce.graph.history import model_input
from app.commerce.graph.tool_node import check_memory_material
from app.commerce.models.chat import usage_metadata
from app.commerce.persistence.preferences import MAX_PREFERENCES, ShoppingPreferences
from app.commerce.persistence.store import Store
from test_commerce import make_client
from test_expert_workflow import ScriptedModel, call, invoke
from test_sse import frames


def change(text, value, *, scope="水杯", attribute="材质"):
    return invoke(call("update_preference", {"scope": scope, "attribute": attribute,
                       "value": value, "quote": text}, "memory"))


def reference(inputs):
    message, = [msg for msg in inputs if msg.text.startswith("本轮参考数据\n")]
    return json.loads(message.text.split("\n", 1)[1])


def test_accounts_windows_stream_and_restart(tmp_path):
    glass, steel = "我平时买水杯喜欢玻璃。", "我以后更喜欢不锈钢水杯。"
    model = ScriptedModel([change(glass, "玻璃"), AIMessage(content="已记录"),
                           change(steel, "不锈钢"), AIMessage(content="已更新")])
    client, store, _ = make_client(tmp_path, model)
    auth = {"Authorization": "Bearer a"}
    first = client.post("/shop-agent/chat", json={"session_id": "window-a", "message": glass}, headers=auth)
    assert first.status_code == 200 and "本轮参考数据" not in first.text
    assert reference(model.seen[0][0])["账号购物偏好"] == []
    expected = [{"scope": "水杯", "attribute": "材质", "value": "玻璃"}]
    assert reference(model.seen[1][0])["账号购物偏好"] == expected
    streamed = client.post("/shop-agent/chat/stream", json={"session_id": "window-b", "message": steel}, headers=auth)
    assert any(event == "done" for event, _ in frames(streamed.text))
    assert reference(model.seen[2][0])["账号购物偏好"] == expected
    assert reference(model.seen[3][0])["账号购物偏好"][0]["value"] == "不锈钢"

    forget = "忘记水杯材质吧。"
    resumed = ScriptedModel([AIMessage(content="已查看"), change(forget, None), AIMessage(content="已忘记"),
                             AIMessage(content="空清单")])
    client, _, _ = make_client(tmp_path, resumed)
    assert client.post("/shop-agent/chat", json={"session_id": "user-b-chat", "message": "看偏好"},
                       headers={"Authorization": "Bearer b"}).is_success
    assert reference(resumed.seen[0][0])["账号购物偏好"] == []
    assert client.post("/shop-agent/chat", json={"session_id": "window-a", "message": forget}, headers=auth).is_success
    assert reference(resumed.seen[1][0])["账号购物偏好"][0]["value"] == "不锈钢"
    assert reference(resumed.seen[2][0])["账号购物偏好"] == []
    assert client.post("/shop-agent/chat", json={"session_id": "window-b", "message": "看偏好"}, headers=auth).is_success
    assert reference(resumed.seen[3][0])["账号购物偏好"] == []
    assert ShoppingPreferences(store, "1001").all() == []


def test_only_current_buyers_words_can_support_a_change(tmp_path):
    model = ScriptedModel([change("我平时喜欢玻璃杯", "玻璃"), AIMessage(content="未写入")])
    client, store, _ = make_client(tmp_path, model)
    assert client.post("/shop-agent/chat", json={"session_id": "window-a", "message": "推荐一个杯子"},
                       headers={"Authorization": "Bearer a"}).is_success
    assert json.loads(model.seen[-1][0][-1].content)["error"] == "PREFERENCE_SOURCE"
    assert not ShoppingPreferences(store, "1001").all()


def test_replay_cannot_restore_an_updated_or_forgotten_preference(tmp_path):
    store = Store(tmp_path / "prefs.db")
    memory = ShoppingPreferences(store, "a")
    memory.change("A", "first", "ALL", "颜色", "浅色")
    memory.change("B", "second", "ALL", "颜色", "深色")
    memory.change("A", "first", "ALL", "颜色", "浅色")
    assert memory.all()[0]["value"] == "深色"
    memory.change("B", "third", "ALL", "颜色", None)
    memory.change("B", "second", "ALL", "颜色", "深色")
    assert not memory.all()
    memory.change("A", "fourth", "ALL", "颜色", "白色")
    memory.change("B", "third", "ALL", "颜色", None)
    assert memory.all()[0]["value"] == "白色"


def test_bounded_complete_profile_and_exact_delete(tmp_path):
    memory = ShoppingPreferences(Store(tmp_path / "prefs.db"), "a")
    for i in range(MAX_PREFERENCES):
        memory.change("A", str(i), f"商品{i}", "颜色", "白色")
    with pytest.raises(BusinessError, match="先删除"):
        memory.change("A", "full", "ALL", "颜色", "深色")
    memory.change("B", "replace", "商品0", "颜色", "蓝色")
    memory.change("B", "delete", "商品1", "颜色", None)
    # 第一次容量不足的事务已回滚，可以用同一调用号正常重试。
    memory.change("A", "full", "ALL", "颜色", "深色")
    assert len(memory.all()) == MAX_PREFERENCES
    memory.change("A", "remove-all-scope", "ALL", "颜色", None)
    assert len(memory.all()) == MAX_PREFERENCES - 1


def test_stable_prefix_and_tool_pairs():
    buyer = HumanMessage(content="推荐杯子")
    search = invoke(call("product_search_tool", {"query": "水杯"}, "search"))
    result = ToolMessage(content="{}", name="product_search_tool", tool_call_id="search")
    state = {"messages": [HumanMessage(content="你好"), AIMessage(content="您好"), buyer, search, result],
             "turn_clock": "2026-11-11 09:00", "turn_preferences": []}
    old = model_input(state, "main")
    state.update(turn_clock="2026-11-11 11:00", turn_preferences=[{"scope": "ALL", "attribute": "颜色", "value": "深色"}])
    new = model_input(state, "main")
    assert old[:3] == new[:3] and old[3] != new[3]
    assert new[4:] == [buyer, search, result]
    assert "账号购物偏好" not in reference(model_input(state, "search_agent"))
    assert len(state["messages"]) == 5


def test_cache_usage_distinguishes_zero_and_absent():
    usage = SimpleNamespace(prompt_tokens=123, completion_tokens=5, total_tokens=128)
    assert "input_token_details" not in usage_metadata(usage)
    usage.prompt_tokens_details = SimpleNamespace(cached_tokens=0)
    assert usage_metadata(usage)["input_token_details"] == {"cache_read": 0}


def test_saved_soft_material_cannot_also_become_a_hard_filter_without_buyer_evidence():
    state = {"messages": [HumanMessage(content="按我现在的喜好找水杯")],
             "turn_preferences": [{"scope": "水杯", "attribute": "材质", "value": "不锈钢"}]}
    args = {"query": "水杯", "material": "不锈钢", "preferences": "偏好不锈钢"}
    with pytest.raises(BusinessError, match="账号偏好只填"):
        check_memory_material(state["messages"][0].content, state["turn_preferences"], args)
    check_memory_material(state["messages"][0].content, state["turn_preferences"], {**args, "material": ""})
    state["messages"] = [HumanMessage(content="这次必须是不锈钢，最好是磨砂不锈钢")]
    check_memory_material(state["messages"][0].content, state["turn_preferences"], args)


def test_another_windows_edit_does_not_change_an_in_flight_turn(tmp_path):
    model = ScriptedModel([invoke(call("product_search_tool", {"query": "水杯"}, "search")),
                           AIMessage(content="选购完成"), AIMessage(content="下一轮")])
    client, store, _ = make_client(tmp_path, model)
    memory = ShoppingPreferences(store, "1001")
    memory.change("other-window", "old", "水杯", "材质", "玻璃")
    original_reply = model.reply

    async def reply(messages, tools):
        answer = await original_reply(messages, tools)
        if len(model.seen) == 1:
            # 模拟另一个已登录窗口在本窗口运行工具期间更新了账号表。
            memory.change("other-window", "new", "水杯", "材质", "不锈钢")
        return answer

    model.reply = reply
    for text in ("推荐水杯", "现在呢"):
        response = client.post("/shop-agent/chat", json={"session_id": "window-a", "message": text},
                               headers={"Authorization": "Bearer a"})
        assert response.is_success
    views = [reference(messages) for messages, _ in model.seen]
    assert views[0] == views[1]
    assert [view["账号购物偏好"][0]["value"] for view in views] == ["玻璃", "玻璃", "不锈钢"]


def test_same_batch_preference_writes_follow_the_buyers_correction(tmp_path):
    old, new = "我平时喜欢浅色", "以后改成深色"
    edits = [call("update_preference", {"scope": "ALL", "attribute": "颜色", "value": value, "quote": quote}, key)
             for value, quote, key in [("浅色", old, "first"), ("深色", new, "second")]]
    model = ScriptedModel([invoke(*edits), AIMessage(content="已记住深色")])
    client, store, _ = make_client(tmp_path, model)
    response = client.post("/shop-agent/chat", headers={"Authorization": "Bearer a"},
                           json={"session_id": "color-choice", "message": f"{old}，{new}。"})
    assert response.is_success
    assert ShoppingPreferences(store, "1001").all()[0]["value"] == "深色"
    assert reference(model.seen[-1][0])["账号购物偏好"][0]["value"] == "深色"


@pytest.mark.parametrize(("text", "quote", "scope", "attribute", "value"), [
    ("我平时喜欢玻璃杯", "我平时喜欢玻璃杯", "水杯", "材质", "不锈钢"),
    ("我平时喜欢玻璃杯", "喜欢玻璃", "ALL", "材质", "玻璃"),
    ("我平时喜欢玻璃杯", "玻璃杯", "餐具", "材质", "玻璃"),
    ("我平时喜欢玻璃杯", "玻璃杯", "水杯", "颜色", "玻璃"),
    ("水杯喜欢玻璃和餐具喜欢陶瓷", "水杯喜欢玻璃和餐具喜欢陶瓷", "水杯", "材质", "陶瓷"),
    ("我不喜欢不锈钢杯，喜欢玻璃杯", "喜欢不锈钢杯", "水杯", "材质", "不锈钢"),
    ("我平时喜欢玻璃杯，不锈钢杯我不喜欢", "不锈钢杯", "水杯", "材质", "不锈钢"),
    ("水杯我喜欢玻璃，餐具我喜欢不锈钢", "水杯我喜欢玻璃，餐具我喜欢不锈钢", "水杯", "材质", "不锈钢"),
    ("我喜欢玻璃杯但对不锈钢过敏", "我喜欢玻璃杯但对不锈钢过敏", "水杯", "材质", "不锈钢"),
])
def test_unsupported_preference_preserves_existing_memory(tmp_path, text, quote, scope, attribute, value):
    model = ScriptedModel([change(quote, value, scope=scope, attribute=attribute),
                           AIMessage(content="请确认要记录的偏好")])
    client, store, _ = make_client(tmp_path, model)
    memory = ShoppingPreferences(store, "1001")
    memory.change("window-a", "before", "水杯", "材质", "陶瓷")
    before = memory.all()
    response = client.post("/shop-agent/chat", json={"session_id": "window-a", "message": text},
                           headers={"Authorization": "Bearer a"})
    assert response.is_success
    assert json.loads(model.seen[-1][0][-1].content)["error"] == "PREFERENCE_MISMATCH"
    assert memory.all() == before
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM preference_calls").fetchone()[0] == 1


@pytest.mark.parametrize(("text", "scope", "attribute", "value"), [
    ("我平时喜欢玻璃杯", "水杯", "材质", "玻璃"),
    ("我不喜欢不锈钢杯，只喜欢玻璃杯", "水杯", "材质", "玻璃"),
    ("我平时不喜欢不锈钢杯", "水杯", "材质", "不喜欢不锈钢"),
    ("买任何商品都偏好浅色", "ALL", "颜色", "浅色"),
    ("我买东西一般优先看性价比", "ALL", "选购倾向", "性价比优先"),
    ("我买背包时品牌偏好甲牌", "背包", "品牌", "甲牌"),
])
def test_consistent_preference_fields_are_accepted(text, scope, attribute, value):
    from app.commerce.tools.preference_source import check_preference_source
    check_preference_source(text, {"quote": text, "scope": scope, "attribute": attribute, "value": value})


def test_unscoped_preference_defaults_to_all_without_changing_cup_preference(tmp_path):
    text = "我平时比较喜欢轻便的材质，你帮我记住"
    args = {"attribute": "材质", "value": "轻便", "quote": text}
    model = ScriptedModel([invoke(call("update_preference", args, "light")), AIMessage(content="已记录")])
    client, store, _ = make_client(tmp_path, model)
    memory = ShoppingPreferences(store, "1001")
    memory.change("window-a", "glass", "水杯", "材质", "玻璃")

    response = client.post("/shop-agent/chat", json={"session_id": "window-a", "message": text},
                           headers={"Authorization": "Bearer a"})
    assert response.is_success
    assert {(p["scope"], p["attribute"], p["value"]) for p in memory.all()} == {
        ("ALL", "材质", "轻便"), ("水杯", "材质", "玻璃")}


def test_delete_does_not_require_quote_or_repeating_fields_in_chat(tmp_path):
    args = {"scope": "ALL", "attribute": "材质", "value": None}
    model = ScriptedModel([invoke(call("update_preference", args, "forget")), AIMessage(content="已删除")])
    client, store, _ = make_client(tmp_path, model)
    profile = ShoppingPreferences(store, "1001")
    other = ShoppingPreferences(store, "2001")
    for memory in (profile, other):
        memory.change("seed", "one", "ALL", "材质", "轻便")
    profile.change("seed", "two", "ALL", "颜色", "白色")
    response = client.post("/shop-agent/chat", headers={"Authorization": "Bearer a"},
                           json={"session_id": "window-a", "message": "帮我把这条删除"})
    assert response.is_success
    assert profile.all() == [{"scope": "ALL", "attribute": "颜色", "value": "白色"}]
    assert other.all() == [{"scope": "ALL", "attribute": "材质", "value": "轻便"}]
