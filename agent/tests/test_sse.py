"""真实 SSE 编码和图检查点，确定性模型验证首段时机、断连释放、重试及工具边界。"""
import asyncio
import json
from types import SimpleNamespace
import pytest
from langchain_core.messages import AIMessage
from app.commerce.config import Config
from app.commerce.models.chat import ChatModel
from app.commerce.api.schemas import ChatRequest
from app.commerce.api.routes import build_router
from app.commerce.api.sse import event_stream
from test_commerce import make_client, FakeModel, DRAFT, QUOTE, trade_dispatch, expert_done

AUTH = {"Authorization": "Bearer a"}
SESSION = "stream-test"


def frames(text):
    result = []
    for block in text.split("\n\n"):
        lines = block.splitlines()
        if len(lines) >= 2 and lines[0].startswith("event: "):
            result.append((lines[0][7:], json.loads(lines[1][6:])))
    return result


def test_stream_auth_and_saved_confirmation(tmp_path):
    model = FakeModel([trade_dispatch(), AIMessage(content="", tool_calls=[{
        "id": "prepare1", "name": "prepare_order", "args": {"draft": DRAFT}, "type": "tool_call",
    }]), expert_done(), AIMessage(content="请核对确认卡。")])
    client, store, gateways = make_client(tmp_path, model)
    body = {"session_id": SESSION, "message": "准备服务"}
    assert client.post("/shop-agent/chat/stream", json=body).status_code == 401
    response = client.post("/shop-agent/chat/stream", json=body, headers=AUTH)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    events = frames(response.text)
    names = [name for name, _ in events]
    assert names.index("tool_start") < names.index("tool_end") < names.index("action") < names.index("done")
    action = next(data for name, data in events if name == "action")
    assert store.get(action["id"], "1001")["status"] == "PENDING"
    assert gateways["Bearer a"].calls == []
    assert events[-1][1]["messages"][-1]["text"] == "请核对确认卡。"
    denied = client.post(f"/shop-agent/sessions/{SESSION}/resume/stream", headers={"Authorization": "Bearer b"}, json={})
    assert denied.status_code == 403 and "text/event-stream" not in denied.headers["content-type"]


class IncrementalModel(FakeModel):
    def __init__(self):
        self.release = asyncio.Event()
        self.cancelled = False
        self.completed = False

    async def reply_stream(self, messages, tools, emit):
        emit("前半段")
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        emit("后半段")
        self.completed = True
        return AIMessage(content="前半段后半段")

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_first_token_before_completion_disconnect_releases_and_resume_works(tmp_path):
    model = IncrementalModel()
    client, _, _ = make_client(tmp_path, model)
    # 直接测试我们的路由与流清理，不依赖 FastAPI 内部的路由挂载表示。
    endpoints = {r.path: r.endpoint for r in build_router(client.app.state.runtime).routes}
    response = await endpoints["/shop-agent/chat/stream"](ChatRequest(session_id=SESSION, message="你好"), "Bearer a")
    iterator = response.body_iterator
    async with asyncio.timeout(5):
        while True:
            frame = await anext(iterator)
            if frame.startswith("event: token"):
                break
        assert "前半段" in frame and not model.completed
        await iterator.aclose()
        assert model.cancelled
        state = await endpoints["/shop-agent/sessions/{identifier}"](SESSION, "Bearer a")
        assert state["resumable"] and state["messages"] == [{"role": "user", "text": "你好"}]
        model.release.set()
        resumed = await endpoints["/shop-agent/sessions/{identifier}/resume/stream"](SESSION, "Bearer a")
        events = frames("".join([part async for part in resumed.body_iterator]))
        done = events[-1][1]
        assert events[-1][0] == "done" and not done["resumable"]
        assert sum(m["role"] == "user" for m in done["messages"]) == 1
        assert done["text"] == "前半段后半段"


def test_stream_error_sanitized_and_can_resume(tmp_path):
    class Flaky(FakeModel):
        async def reply_stream(self, messages, tools, emit):
            emit("临时片段")
            raise RuntimeError("secret-api-key-and-internal-url")
    client, _, _ = make_client(tmp_path, Flaky())
    response = client.post("/shop-agent/chat/stream", headers=AUTH, json={"session_id": SESSION, "message": "测试"})
    events = frames(response.text)
    assert events[-1][0] == "error" and not any(name == "done" for name, _ in events)
    assert "secret-api" not in response.text
    assert client.get(f"/shop-agent/sessions/{SESSION}", headers=AUTH).json()["resumable"]


@pytest.mark.asyncio
async def test_heartbeat_and_close_cancel_worker():
    stopped, closed = asyncio.Event(), asyncio.Event()
    async def produce(queue):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    async def close():
        closed.set()
    stream = event_stream(produce, close, heartbeat=0.01)
    assert await anext(stream) == ": keep-alive\n\n"
    await stream.aclose()
    assert stopped.is_set() and closed.is_set()


class ProviderStream:
    def __init__(self, parts):
        self.parts, self.closed = parts, False
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        self.closed = True
    def __aiter__(self):
        return self.iterate()
    async def iterate(self):
        for part in self.parts:
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content=part.get("text"), tool_calls=part.get("calls")),
                finish_reason=part.get("finish"),
            )])


@pytest.mark.asyncio
async def test_provider_fragments_assemble_tool_arguments_only_on_completion():
    model = ChatModel(Config(key="test", model="test"))
    await model.close()
    call = lambda name, args, identifier=None: SimpleNamespace(index=0, id=identifier, function=SimpleNamespace(name=name, arguments=args))
    stream = ProviderStream([
        {"text": "正在"}, {"text": "查询"},
        {"calls": [call("get_", '{"order', "c1")]},
        {"calls": [call("order", 'Id":"123"}')]}, {"finish": "tool_calls"},
    ])
    async def create(**kwargs):
        assert kwargs["stream"] is True
        return stream
    model.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    chunks = []
    answer = await model.reply_stream([], [], chunks.append)
    assert chunks == ["正在", "查询"]
    assert answer.tool_calls[0]["args"] == {"orderId": "123"}
    assert answer.tool_calls[0]["name"] == "get_order" and stream.closed
    stream.parts = [{"text": "半段"}, {"finish": "length"}]
    with pytest.raises(ValueError):
        await model.reply_stream([], [], lambda text: None)
