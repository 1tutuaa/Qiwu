"""模型协议适配：完整响应与真实流式响应，不决定图路由。"""
import json
from openai import APIStatusError, AsyncOpenAI
from langchain_core.messages import AIMessage, convert_to_openai_messages
from langchain_core.utils.function_calling import convert_to_openai_tool
from ..errors import BusinessError
from ..governance.tracing import trace_model

class ChatModel:
    """OpenAI 协议只负责模型适配；流程控制由 LangGraph 承担。"""

    def __init__(self, config):
        self.config = config
        self.client = AsyncOpenAI(
            api_key=config.key,
            base_url=config.base_url,
            timeout=45,
            # 禁止 SDK 隐藏重试；失败通过显式恢复进入同一运行预算账本。
            max_retries=0,
        ) if config.key and config.model else None
        self.bailian = AsyncOpenAI(api_key=config.bailian_key, base_url=config.bailian_url,
                                   timeout=45, max_retries=0) if config.bailian_key and config.bailian_model else None

    async def close(self):
        if self.client:
            await self.client.close()
        if self.bailian:
            await self.bailian.close()

    async def _create(self, **request):
        """普通、结构化与流式请求都优先走百炼；仅在开始输出前遇到明确欠费错误才改走备用线路。"""
        if self.bailian:
            options = dict(request)
            options["max_tokens"] = options.pop("max_completion_tokens")
            if self.config.bailian_model.startswith("deepseek-v4"):
                options["extra_body"] = {"enable_thinking": False}
            try:
                result = await self.bailian.chat.completions.create(model=self.config.bailian_model, **options)
                return result, "bailian"
            except APIStatusError as error:
                body = error.body if isinstance(error.body, dict) else {}
                billing_codes = {"arrearage", "isv.out_of_service", "insufficient_balance_error"}
                codes = {str(body.get(field, "")).lower() for field in ("code", "type")}
                if not self.client or not (error.status_code == 402 or codes & billing_codes):
                    raise
        if not self.client:
            raise BusinessError("MODEL_UNCONFIGURED", "请配置百炼 DASHSCOPE_API_KEY 后使用智能导购。")
        return await self.client.chat.completions.create(model=self.config.model, **request), "direct"

    async def summarize(self, messages):
        return await self._json_reply(messages, 1800, 80)

    async def cancellation_intent(self, messages):
        return await self._json_reply(messages, 240, 25)

    @trace_model
    async def _json_reply(self, messages, max_tokens, timeout):
        result, provider = await self._create(messages=convert_to_openai_messages(messages),
                                    response_format={"type": "json_object"}, max_completion_tokens=max_tokens, timeout=timeout)
        choice = result.choices[0]
        if choice.finish_reason != "stop":
            raise ValueError("结构化结果未完整生成")
        return AIMessage(content=choice.message.content or "", usage_metadata=usage_metadata(result.usage),
                         response_metadata={"model": result.model, "provider": provider})

    @trace_model
    async def reply(self, messages, tools):
        result, provider = await self._create(
            messages=convert_to_openai_messages(messages),
            **({"tools": [convert_to_openai_tool(t) for t in tools]} if tools else {}),
            max_completion_tokens=1800,
        )
        message = result.choices[0].message
        calls = []
        for call in message.tool_calls or []:
            args = json.loads(call.function.arguments)
            calls.append(
                {
                    "name": call.function.name,
                    "args": args,
                    "id": call.id,
                    "type": "tool_call",
                }
            )
        return AIMessage(content=message.content or "", tool_calls=calls,usage_metadata=usage_metadata(getattr(result,"usage",None)),
                         response_metadata={"model": result.model, "provider": provider})

    @trace_model
    async def reply_stream(self, messages, tools, emit):
        """转发供应商真实文本增量；工具参数先按 index 拼完整，结束后才交给图执行。

        只发送正文，不把工具 JSON、令牌、推理字段或供应商原始响应发给页面。
        网络中断或截断时抛错，图不提交半个 AIMessage，后续从检查点重试该节点。
        """
        stream, provider = await self._create(
            messages=convert_to_openai_messages(messages),
            **({"tools": [convert_to_openai_tool(t) for t in tools]} if tools else {}),
            max_completion_tokens=1800,
            stream=True,
            stream_options={"include_usage":True},
        )
        parts, calls, finish, usage = [], {}, None, None
        metadata = {"provider": provider}
        async with stream:
            async for chunk in stream:
                if model_name := getattr(chunk, "model", None):
                    metadata["model"] = model_name
                usage = usage_metadata(getattr(chunk,"usage",None)) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.delta.content:
                    parts.append(choice.delta.content)
                    emit(choice.delta.content)
                for delta in choice.delta.tool_calls or []:
                    call = calls.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
                    if delta.id:
                        call["id"] += delta.id
                    if delta.function:
                        call["name"] += delta.function.name or ""
                        call["arguments"] += delta.function.arguments or ""
                if choice.finish_reason:
                    finish = choice.finish_reason
        if finish not in {"stop", "tool_calls"}:
            raise ValueError("模型流未完整结束")
        parsed = []
        for _, call in sorted(calls.items()):
            args = json.loads(call["arguments"])
            if not call["id"] or not call["name"] or not isinstance(args, dict):
                raise ValueError("工具调用不完整")
            parsed.append({"id": call["id"], "name": call["name"], "args": args, "type": "tool_call"})
        return AIMessage(content="".join(parts), tool_calls=parsed,usage_metadata=usage, response_metadata=metadata)


def usage_metadata(value):
    if value is None:
        return None
    usage = {"input_tokens": value.prompt_tokens, "output_tokens": value.completion_tokens,
             "total_tokens": value.total_tokens}
    # 百炼兼容接口可能只返回总用量。有命中明细时才记，区分“零命中”和“未知”。
    details = getattr(value, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", None)
    if cached is None:
        cached = getattr(value, "prompt_cache_hit_tokens", None)
    if isinstance(cached, int) and cached >= 0:
        usage["input_token_details"] = {"cache_read": cached}
    return usage
