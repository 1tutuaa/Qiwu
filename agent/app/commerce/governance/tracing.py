"""Langfuse 记录图、模型和业务请求；当前观测上下文随异步子任务传播。"""
import asyncio
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache, wraps

from langchain_core.messages import convert_to_openai_messages
from langchain_core.utils.function_calling import convert_to_openai_tool
from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler


logger = logging.getLogger(__name__)
_active_client = ContextVar("commerce_langfuse", default=None)
_credential = re.compile(r"(?:Bearer\s+\S+|(?:sk-|pk-lf-|ghp_)[A-Za-z0-9_-]{16,})", re.I)
_secret_fields = {"authorization", "api_key", "secret_key", "token", "access_token", "password"}


def mask_credentials(*, data, **kwargs):
    if isinstance(data, dict):
        return {key: "[REDACTED]" if str(key).lower() in _secret_fields
                else mask_credentials(data=value) for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_credentials(data=value) for value in data]
    if isinstance(data, str):
        return _credential.sub("[REDACTED]", data)
    return data


@lru_cache(maxsize=4)
def _client(public_key, secret_key, base_url, environment, release):
    return Langfuse(public_key=public_key, secret_key=secret_key, base_url=base_url,
                    environment=environment, release=release, timeout=5, mask=mask_credentials)


def configured_client(config):
    if not config.langfuse_configured:
        return None
    try:
        return _client(config.langfuse_public_key, config.langfuse_secret_key,
                       config.langfuse_base_url, config.langfuse_environment, config.langfuse_release)
    except Exception as error:
        logger.warning("Langfuse initialization failed (%s)", type(error).__name__)
        return None


async def flush_traces(config):
    client = configured_client(config)
    if client is not None:
        try:
            await asyncio.to_thread(client.flush)
        except Exception as error:
            logger.warning("Langfuse flush failed (%s)", type(error).__name__)


@contextmanager
def request_trace(config, name, *, owner, session, input):
    client = configured_client(config)
    token = _active_client.set(client)
    try:
        if client is None:
            yield None
            return
        with propagate_attributes(user_id=owner, session_id=f"shop:{owner}:{session}"):
            with client.start_as_current_observation(name=name, input=input) as span:
                yield span
    finally:
        _active_client.reset(token)


def traced_config(config, public_key):
    client = _active_client.get()
    if client is None:
        return config
    return {**config, "callbacks": [*config.get("callbacks", []), CallbackHandler(public_key=public_key)]}


@contextmanager
def observation(name, *, input, metadata=None, as_type="span"):
    client = _active_client.get()
    if client is None:
        yield None
        return
    with client.start_as_current_observation(name=name, as_type=as_type,
                                              input=input, metadata=metadata) as span:
        yield span


def trace_model(method):
    @wraps(method)
    async def traced(self, messages, *args, **kwargs):
        if _active_client.get() is None:
            return await method(self, messages, *args, **kwargs)
        tools = args[0] if args and isinstance(args[0], list) else []
        request = {"messages": convert_to_openai_messages(messages),
                   "tools": [convert_to_openai_tool(tool) for tool in tools]}
        with observation(f"model.{method.__name__}", input=request, as_type="generation") as span:
            result = await method(self, messages, *args, **kwargs)
            metadata = result.response_metadata or {}
            usage = result.usage_metadata
            usage_details = ({"input": usage["input_tokens"], "output": usage["output_tokens"],
                              "total": usage["total_tokens"]} if usage else None)
            span.update(output={"content": result.content, "tool_calls": result.tool_calls},
                        model=metadata.get("model"), metadata={"provider": metadata.get("provider")},
                        usage_details=usage_details)
            return result
    return traced
