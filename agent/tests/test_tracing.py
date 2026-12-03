import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langfuse import Langfuse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.commerce.config import Config
from app.commerce.governance import tracing
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.store import Store


@pytest.mark.asyncio
async def test_graph_model_tool_and_session_share_trace(tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    client = Langfuse(public_key="pk-lf-test-graph-tracing", secret_key="sk-lf-test-graph-tracing",
                      span_exporter=exporter, mask=tracing.mask_credentials)
    monkeypatch.setattr(tracing, "configured_client", lambda config: client)
    config = Config(langfuse_public_key="pk-lf-test-graph-tracing")

    @tool
    async def get_order(orderId: str) -> dict:
        """查询测试订单。"""
        with tracing.observation("java.request", input={"orderId": orderId}) as span:
            result = {"orderId": orderId, "status": "PENDING_PAYMENT"}
            span.update(output=result)
            return result

    class Model:
        def __init__(self):
            self.answers = [AIMessage(content="", tool_calls=[
                {"id": "call-order", "name": "get_order", "args": {"orderId": "123"}}]),
                AIMessage(content="订单尚未付款。")]

        @tracing.trace_model
        async def reply(self, messages, tools):
            response = self.answers.pop(0)
            response.response_metadata = {"model": "fixture-model", "provider": "fixture"}
            response.usage_metadata = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
            return response

    async with open_conversation(Model(), [get_order], [], Store(tmp_path / "store.db"),
                                 "test-buyer", "trace-session", config) as conversation:
        await conversation.run("查询订单123")
    client.flush()
    spans = exporter.get_finished_spans()
    names = [span.name for span in spans]
    assert "conversation.run" in names and "java.request" in names
    assert names.count("model.reply") == 2 and "get_order" in names
    assert len({span.context.trace_id for span in spans}) == 1
    generation = next(span for span in spans if span.name == "model.reply")
    assert generation.parent is not None
    model_parent = next(span for span in spans if span.context.span_id == generation.parent.span_id)
    assert model_parent.name == "agent.main"
    java = next(span for span in spans if span.name == "java.request")
    java_parent = next(span for span in spans if span.context.span_id == java.parent.span_id)
    assert java_parent.name == "tool.execute.get_order"
    assert "fixture-model" in json.dumps(dict(generation.attributes))
    assert any("trace-session" in json.dumps(dict(span.attributes)) for span in spans)


def test_tracing_disabled_and_credentials_masked():
    config = Config()
    callbacks = {"configurable": {"thread_id": "test"}}
    with tracing.request_trace(config, "disabled", owner="test", session="test", input={}):
        assert tracing.traced_config(callbacks, "") is callbacks
        with tracing.observation("disabled-child", input={}) as span:
            assert span is None
    assert not config.langfuse_configured
    value = tracing.mask_credentials(data={"Authorization": "Bearer some-secret",
                                            "api_key": "some-secret", "skuId": "SKU123"})
    assert value == {"Authorization": "[REDACTED]", "api_key": "[REDACTED]", "skuId": "SKU123"}
