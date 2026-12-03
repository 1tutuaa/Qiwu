"""主导购节点：向页面输出正文，处理取消确认，然后调用主模型。"""
import uuid
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from .cancellation import cancellation_context, cancellation_result, cancellation_turn, checked_cancel_text
from .model_step import model_step


def build_main_node(model, tools, execution, skill_directory):
    async def main_node(state, config: RunnableConfig):
        writer = get_stream_writer()
        identifier = uuid.uuid4().hex
        writer({"event": "message_start", "data": {"id": identifier}})
        run = state.get("run_id") or uuid.uuid4().hex
        def finish(text):
            writer({"event":"token","data":{"id":identifier,"text":text}})
            return {"messages":[AIMessage(content=text,id=identifier)],"run_id":run}
        cancel_context = None
        if any(t.name == "prepare_cancel" for t in tools):
            result = cancellation_result(state["messages"])
            if result:
                return finish(result)
            cancel_context = cancellation_context(state["messages"])
            planned = (await cancellation_turn(model, execution, cancel_context, run)
                       if cancel_context and isinstance(state["messages"][-1], HumanMessage) else None)
            if planned is not None:
                if not planned.tool_calls:
                    return finish(planned.content)
                planned.id = identifier
                return {"messages": [planned], "steps": state.get("steps", 0) + 1, "run_id": run}

        streaming = (not cancel_context and config.get("configurable", {}).get("stream_output")
                     and hasattr(model, "reply_stream"))

        def emit(text):
            writer({"event": "token", "data": {"id": identifier, "text": text}})

        async def reply(inputs, allowed):
            if streaming:
                return await model.reply_stream(inputs, allowed, emit)
            response = await model.reply(inputs, allowed)
            return checked_cancel_text(response) if cancel_context else response

        update = await model_step(state, "main", tools, execution, reply, step_limit=6,
                                  run=run, identifier=identifier, skill_directory=skill_directory)
        # 流式模型正文已发送；提前结束的提示或整段回复在此发送一次。
        text = update["messages"][0].content
        if text and (not streaming or "steps" not in update):
            emit(text)
        return update

    return main_node
