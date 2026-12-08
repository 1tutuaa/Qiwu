"""单次模型调用的公共部分：上下文、执行上限和用量记账。"""
import time
import uuid

from langchain_core.messages import AIMessage
from ..context.model_input import model_input
from ..errors import BusinessError
from ..governance.budget import estimate_input
from ..governance.tracing import observation


async def model_step(state, role, tools, execution, reply, *, step_limit, run=None, identifier=None, skill_directory=""):
    run = run or state.get("run_id") or uuid.uuid4().hex
    identifier = identifier or uuid.uuid4().hex

    def finish(text):
        update = {"messages": [AIMessage(content=text, id=identifier)], "run_id": run}
        if role != "main":
            update["partial"] = True
        return update

    if role != "main" and state.get("compact_stop"):
        return finish(state["compact_stop"])

    if state.get("stalled"):
        return finish("重复查询未获得新信息，已停止继续查询。可以根据已有商品缩小条件，或说明还需要比较哪些规格。")
    if state.get("steps", 0) >= step_limit:
        return finish("本轮已达到查询上限，请根据已有结果缩小问题后继续。")
    inputs = model_input(state, role, skill_directory)
    estimate = estimate_input(inputs, tools)
    call, response = None, None
    if execution:
        if estimate > execution.config.input_token_limit:
            return finish("当前材料过多，请缩小本次查询范围。")
        try:
            call = execution.ledger.reserve(run,execution.owner,execution.session,estimate+1800,
                                            execution.config.token_budget, max_calls=12)
        except BusinessError as error:
            if error.code != "TOKEN_BUDGET": raise
            return finish(error.message)
    started = time.monotonic()
    status, code = "ok", ""
    try:
        with observation(f"agent.{role}", as_type="agent", input={"run_id": run},
                         metadata={"role": role, "dispatch_id": state.get("dispatch_id")}) as span:
            response = await reply(inputs, tools)
            if span:
                span.update(output={"message_id": identifier, "tool_calls": response.tool_calls,
                                    "content": response.content})
    except BaseException as error:
        status, code = "error", type(error).__name__
        raise
    finally:
        if execution and call:
            elapsed = int((time.monotonic()-started)*1000)
            usage = getattr(response, "usage_metadata", None)
            execution.ledger.settle(call, usage, elapsed)
            details = (usage or {}).get("input_token_details", {})
            cache = {"cached_input_tokens": details["cache_read"]} if "cache_read" in details else {}
            execution.ledger.event(run, "model", role, status, elapsed, code=code,
                                   input_estimate=estimate, **cache)
    response.id = identifier
    return {"messages": [response], "steps": state.get("steps", 0) + 1,
            "run_id": run}
