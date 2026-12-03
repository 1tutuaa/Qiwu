"""无工具的结构化模型调用，共享会话预算、超时与用量结算。"""
import asyncio
import json
import time
from langchain_core.messages import SystemMessage, HumanMessage
from ..errors import BusinessError
from .budget import estimate_input


async def model_json(invoke, stage, policy, payload, execution, run):
    request = [SystemMessage(content=policy), HumanMessage(content=json.dumps(payload, ensure_ascii=False))]
    estimate = estimate_input(request, [])
    if execution and estimate > execution.config.input_token_limit:
        raise BusinessError("CONTEXT_CAPACITY", "核对材料超过窗口，请简述本次要求。")
    call = (execution.ledger.reserve(run, execution.owner, execution.session, estimate + 800,
                                     execution.config.token_budget, max_calls=12)
            if execution else None)
    started, response, status = time.monotonic(), None, "error"
    try:
        async with asyncio.timeout(35):
            response = await invoke(request)
        result = json.loads(response.content)
        status = "ok"
        return result
    finally:
        if execution:
            elapsed = int((time.monotonic() - started) * 1000)
            execution.ledger.settle(call, getattr(response, "usage_metadata", None), elapsed)
            execution.ledger.event(run, "model", stage, status, elapsed, input_estimate=estimate)
