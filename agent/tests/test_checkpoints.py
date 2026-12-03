"""持久化边界回归：使用真实 SQLite saver，模型和 Java 使用确定性夹具。"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from app.commerce.persistence.checkpoints import open_conversation
from test_commerce import make_client, FakeModel, DRAFT, QUOTE, trade_dispatch, expert_done

AUTH = {"Authorization": "Bearer a"}
SESSION = "checkpoint-test"
URL = f"/shop-agent/sessions/{SESSION}"


class RecordingModel(FakeModel):
    def __init__(self, answers):
        super().__init__(answers)
        self.inputs = []

    async def reply(self, messages, tools):
        self.inputs.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_messages_survive_restart_and_next_turn_does_not_duplicate(tmp_path):
    client, _, _ = make_client(tmp_path, FakeModel([AIMessage(content="记住了")]))
    assert client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "我住春和社区"}).status_code == 200
    model = RecordingModel([AIMessage(content="春和社区")])
    restarted, _, _ = make_client(tmp_path, model)
    assert len(restarted.get(URL, headers=AUTH).json()["messages"]) == 2
    result = restarted.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "我住哪里"})
    assert result.status_code == 200
    assert len(result.json()["messages"]) == 4
    assert [m.content for m in model.inputs[0] if isinstance(m, HumanMessage)] == ["我住春和社区", "我住哪里"]


def test_empty_session_and_resume_enforce_ownership(tmp_path):
    client, _, _ = make_client(tmp_path)
    for _ in range(2):
        data = client.get(URL, headers=AUTH).json()
        assert data["messages"] == []
        assert not data["resumable"]
    other = {"Authorization": "Bearer b"}
    assert client.get(URL, headers=other).status_code == 403
    assert client.post(URL + "/resume", headers=other, json={}).status_code == 403


def test_resume_after_tool_checkpoint_preserves_sources_and_does_not_rerun_tool(tmp_path, monkeypatch):
    tool_call = AIMessage(content="", tool_calls=[{"id": "rag1", "name": "search_shopping_knowledge", "args": {"query": "未付款订单取消规则"}, "type": "tool_call"}])
    client, _, _ = make_client(tmp_path, RecordingModel([tool_call, RuntimeError("simulated outage")]))
    failed = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "能取消吗"})
    assert failed.status_code == 409
    assert client.get(URL, headers=AUTH).json()["resumable"]
    blocked = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "新问题"})
    assert blocked.json()["code"] == "RECOVERY_REQUIRED"
    model = RecordingModel([AIMessage(content="请按规则确认取消条件")])
    restarted, _, _ = make_client(tmp_path, model)
    # 新实例知识工具若执行会失败；恢复必须直接走检查点中的 model 下一跳。
    async def forbidden_search(*args, **kwargs):
        raise AssertionError("已经完成的工具不应再次执行")
    monkeypatch.setattr("app.commerce.rag.index.KnowledgeIndex.search", forbidden_search)
    # 通过新模型输入确认持久化的 ToolMessage 与规则依据已被加载。
    result = restarted.post(URL + "/resume", headers=AUTH, json={})
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["sources"] and not data["resumable"]
    assert len(model.inputs) == 1
    assert sum(isinstance(m, HumanMessage) for m in model.inputs[0]) == 1
    assert any(getattr(m, "name", None) == "search_shopping_knowledge" for m in model.inputs[0])
    # 已完成的 resume 是读取，不重复运行模型。
    assert restarted.post(URL + "/resume", headers=AUTH, json={}).status_code == 200
    assert len(model.inputs) == 1


def test_done_receipt_repaired_without_second_java_call(tmp_path, monkeypatch):
    from app.commerce.persistence.checkpoints import Conversation
    client, store, gateways = make_client(tmp_path)
    card = store.prepare("1001", SESSION, "order", QUOTE)
    original = Conversation.sync_receipts
    async def fail(self):
        raise RuntimeError("checkpoint temporarily unavailable")
    monkeypatch.setattr(Conversation, "sync_receipts", fail)
    with pytest.raises(RuntimeError):
        client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True})
    assert store.get(card["id"], "1001")["status"] == "DONE"
    monkeypatch.setattr(Conversation, "sync_receipts", original)
    for _ in range(2):
        assert client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True}).status_code == 200
    assert len(gateways["Bearer a"].calls) == 1
    history = client.get(URL, headers=AUTH).json()["messages"]
    assert len(history) == 2 and "订单" in history[-1]["text"]


@pytest.mark.asyncio
async def test_reading_checkpoint_does_not_discard_unsummarized_history(tmp_path):
    _, store, _ = make_client(tmp_path)
    async with open_conversation(FakeModel(), [], [], store, "1001", SESSION) as conversation:
        messages = []
        for i in range(30):
            messages += [HumanMessage(content=f"问题{i}"), AIMessage(content=f"回答{i}")]
        await conversation.graph.aupdate_state(conversation.config, {"messages": messages}, as_node="model")
        state = await conversation.sync_receipts()
        assert len(state.values["messages"]) == 60
        assert state.values["messages"][0].content == "问题0"
        assert not state.next


def test_confirm_while_graph_pending_does_not_destroy_next_step(tmp_path):
    model = RecordingModel([
        trade_dispatch(), AIMessage(content="", tool_calls=[{"id": "p1", "name": "prepare_order", "args": {"draft": DRAFT}, "type": "tool_call"}]), expert_done(),
        RuntimeError("model failed"), AIMessage(content="草稿已准备"),
    ])
    client, store, gateways = make_client(tmp_path, model)
    assert client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "准备服务"}).status_code == 409
    card = store.pending(SESSION, "1001")[0]
    assert client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True}).status_code == 200
    assert client.get(URL, headers=AUTH).json()["resumable"]
    data = client.post(URL + "/resume", headers=AUTH, json={}).json()
    assert not data["resumable"] and "订单" in data["messages"][-1]["text"]
    assert len(gateways["Bearer a"].calls) == 1


def test_tools_node_replay_reuses_already_confirmed_card(tmp_path):
    model = RecordingModel([
        trade_dispatch(), AIMessage(content="", tool_calls=[
            {"id": "prepare-1", "name": "prepare_order", "args": {"draft": DRAFT}, "type": "tool_call"},
            {"id": "read-2", "name": "list_my_orders", "args": {}, "type": "tool_call"},
        ]), expert_done(), AIMessage(content="已恢复查询"),
    ])
    client, store, gateways = make_client(tmp_path, model)
    gateway = gateways["Bearer a"]
    async def failed_read():
        raise RuntimeError("工具批次在第二项失败")
    gateway.mine = failed_read
    assert client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "准备并查询"}).status_code == 409
    card = store.pending(SESSION, "1001")[0]
    assert client.post(f"/shop-agent/actions/{card['id']}/decision", headers=AUTH, json={"approved": True}).status_code == 200
    async def successful_read():
        return []
    gateway.mine = successful_read
    result = client.post(URL + "/resume", headers=AUTH, json={})
    assert result.status_code == 200, result.text
    assert result.json()["pending_actions"] == []
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 1
    assert len(gateway.calls) == 1


def test_duplicate_drafts_keep_call_alias_after_completion(tmp_path):
    _, store, _ = make_client(tmp_path)
    one = store.prepare("1001", SESSION, "order", QUOTE, "tool-one")
    two = store.prepare("1001", SESSION, "order", QUOTE, "tool-two")
    assert one["id"] == two["id"]
    store.status(one["id"], "1001", "DONE", {"errandId": "123"})
    assert store.prepare("1001", SESSION, "order", QUOTE, "tool-two")["status"] == "DONE"


def test_provider_reusing_tool_id_in_new_turn_creates_new_action(tmp_path):
    calls = lambda: AIMessage(content="", tool_calls=[{"id": "call_0", "name": "prepare_order", "args": {"draft": DRAFT}, "type": "tool_call"}])
    client, _, gateways = make_client(tmp_path, FakeModel([trade_dispatch(), calls(), expert_done(), AIMessage(content="请确认"),
                                                          trade_dispatch(), calls(), expert_done(), AIMessage(content="再次确认")]))
    one = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "第一单"}).json()["pending_actions"][0]
    assert client.post(f"/shop-agent/actions/{one['id']}/decision", headers=AUTH, json={"approved": True}).status_code == 200
    two = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": "再准备一单相同服务"}).json()["pending_actions"][0]
    assert two["id"] != one["id"] and len(gateways["Bearer a"].calls) == 1


