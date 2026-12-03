import json
import httpx
import pytest
from langchain_core.messages import HumanMessage
from openai import AsyncOpenAI, APIStatusError

from app.commerce.config import Config
from app.commerce.models.chat import ChatModel


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code,fallback", [
    (200, "", False), (402, "payment_required", True), (400, "Arrearage", True),
    (403, "AccessDenied", False), (401, "invalid_api_key", False), (429, "rate_limit_exceeded", False),
])
async def test_bailian_first_and_only_billing_refusals_fall_back(status, code, fallback):
    seen = []

    def serve(request):
        seen.append((request.url.host, request.headers["Authorization"]))
        params = json.loads(request.content)
        if request.url.host == "bailian.test":
            assert params["model"] == "deepseek-v4.1-flash-1017" and params["max_tokens"] == 1800
            assert params["enable_thinking"] is False
            if status != 200:
                return httpx.Response(status, json={"error": {"code": code, "message":"fixture"}})
        else:
            assert params["model"] == "test" and params["max_completion_tokens"] == 1800
            assert "enable_thinking" not in params
        return httpx.Response(200, json={"id": "ok", "object": "chat.completion", "created": 1, "model": params["model"],
                                        "choices": [{"index": 0, "finish_reason": "stop",
                                                     "message": {"role": "assistant", "content": "收到"}}]})

    model = ChatModel(Config(model="test", key="primary-demo", bailian_key="bailian-demo"))
    await model.close()
    def client(host, key):
        return AsyncOpenAI(api_key=key, base_url=f"https://{host}/v1", max_retries=0,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    model.client = client("primary.test", "primary-demo")
    model.bailian = client("bailian.test", "bailian-demo")
    try:
        if status == 200 or fallback:
            result = await model.reply([HumanMessage(content="hi")], [])
            assert result.response_metadata["model"] == ("test" if fallback else "deepseek-v4.1-flash-1017")
            assert result.response_metadata["provider"] == ("direct" if fallback else "bailian")
        else:
            with pytest.raises(APIStatusError):
                await model.reply([HumanMessage(content="hi")], [])
        expected = [("bailian.test", "Bearer bailian-demo")]
        if fallback:
            expected.append(("primary.test", "Bearer primary-demo"))
        assert seen == expected
    finally:
        await model.close()
