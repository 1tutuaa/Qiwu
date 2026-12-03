"""工具节点：白名单分发、异常转换、调用去重上下文与工具事件。"""
import json
import asyncio
import time
from pydantic import ValidationError
from langchain_core.messages import ToolMessage
from langgraph.config import get_stream_writer
from langchain_core.runnables import RunnableConfig
from ..agents.roles import EXPERT_ROLES
from ..agents.results import result_message
from ..errors import BusinessError
from ..tools.context import TOOL_CALL_ID
from ..tools.preference_source import check_preference_source
from ..tools.price_source import check_price_source
from ..governance.execution import TRACE_ID
from ..persistence.evidence import project
from ..governance.tracing import observation


def check_memory_material(buyer_text, profile, args):
    """发现模型把账号中的软偏好又填进硬筛选时，先要求它核对买家原话。"""
    material = args.get("material")
    if not material or not isinstance(material, str) or material not in (args.get("preferences") or ""):
        return
    if material in buyer_text:
        return
    # 原话中没有提到的账号材质只参与排序，不能缩窄商品候选。
    if any(material in item["value"] for item in profile):
        raise BusinessError("MATERIAL_CONFLICT", "买家本轮未指定这项材质，账号偏好只填 preferences。"
                            "如在延续此前明确要求的硬条件，请核对原话，硬材质仅填 material。")


def build_tools_node(tools, events, execution, *, expert):
    allowed = {tool.name: tool for tool in tools}

    async def run_one(state, call, config):
        name, args = call["name"], call["args"]
        run = state["run_id"]
        call_key = f"{state['request_id']}:{call['id']}"
        if expert:
            call_key = f"{state['dispatch_id']}:{call_key}"

        role = EXPERT_ROLES.get(name) if not expert else None
        progress = {"id": call_key, "tool": role or name}
        writer = get_stream_writer()
        writer({"event": "tool_start", "data": progress})
        started = time.monotonic()
        token = TOOL_CALL_ID.set(call_key)
        trace = TRACE_ID.set(run)
        try:
            if name not in allowed:
                raise ValueError("未开放的工具")
            if state.get("skip"):
                raise BusinessError("TOOL_LIMIT", "本批工具调用已达上限，请根据已有结果回答。")
            if name == "product_search_tool":
                # 买家说大瓶时，前轮推荐过的罐装不能变成本轮硬条件。
                if (args.get("unitSizeOrder") in {"large_first", "small_first"}
                        and args.get("productType") in {"罐装", "听装"}
                        and "瓶" in state["buyer_text"]
                        and not any(word in state["buyer_text"] for word in ("罐", "听"))):
                    args = {**args, "productType": ""}
                check_price_source(state["buyer_text"], args.get("maxPriceCents"))
                if not expert:
                    check_memory_material(state["buyer_text"], state["preferences"], args)
            if name == "update_preference":
                check_preference_source(state["buyer_text"], args)

            # 专家可能多次请求模型，沿用父轮次时限。普通业务工具最多等待 20 秒。
            tool_config = config
            if name == "prepare_cart_order":
                tool_config = {**config, "configurable": {**config["configurable"], "cart": state.get("cart")}}
            if role:
                # 原话由 route_tools 从本轮买家消息提取。模型只负责填写分工说明。
                expert_turn = {"run_id": run, "turn_clock": state.get("turn_clock"),
                               "buyer_text": state["buyer_text"], "cart": state.get("cart")}
                tool_config = {**config, "configurable": {**config["configurable"], "expert_turn": expert_turn}}
            async with asyncio.timeout(None if role else 20):
                with observation(f"tool.execute.{name}", as_type="tool", input=args,
                                 metadata={"tool_call_id": call_key, "run_id": run}) as span:
                    result = await allowed[name].ainvoke(args, config=tool_config)
                    if span:
                        span.update(output=result)
            if name == "product_search_tool":
                result["appliedSearch"] = args
        except BusinessError as error:
            result = {"error": error.code, "message": error.message}
        except ValidationError:
            result = {"error": "INVALID_ARGUMENTS", "message": "工具参数不合法，请核对字段。"}
        except (TypeError, ValueError):
            if role:
                raise
            result = {"error": "INVALID_ARGUMENTS", "message": "工具参数不完整或不合法，请补充后再调用。"}
        except TimeoutError:
            if role:
                raise
            result = {"error": "TOOL_TIMEOUT", "message": "查询超时，请稍后重试。"}
        except Exception as error:
            if execution:
                execution.ledger.event(run, "dispatch" if role else "tool", role or name, "error",
                                       int((time.monotonic() - started) * 1000), code=type(error).__name__)
            raise
        finally:
            TOOL_CALL_ID.reset(token)
            TRACE_ID.reset(trace)

        return finish_call(call, result, run, role, progress, started, writer)

    def finish_call(call, result, run, role, progress, started, writer):
        """记录完整证据，再分别生成给页面的事件和给模型的工具消息。"""
        name = call["name"]
        status = "error" if "error" in result or result.get("status") == "unverified" else "ok"
        if result.get("status") == "partial":
            status = "partial"
        events.append({"tool": role or name, "status": status})
        ref = None
        if execution:
            elapsed = int((time.monotonic() - started) * 1000)
            if role:
                execution.ledger.event(run, "dispatch", role, result.get("status", status), elapsed)
                if result.get("cards"):
                    result["cards"] = [execution.store.get(card["id"], execution.owner) for card in result["cards"]]
            else:
                execution.ledger.event(run, "tool", name, status, elapsed, code=result.get("error", ""),
                                       action_id=result.get("pending_action", {}).get("id"))
            ref = execution.evidence.save(execution.owner, execution.session, result)

        # 专家的汇总保留展示卡片。普通工具向页面和模型提供同一份精简结果。
        view = project(result, ref) if ref and not role and name != "load_skill" else result
        writer({"event": "tool_end", "data": {**progress, "status": status}})
        if not expert:
            # 商品等本批工具汇合后统一编号、发布，不能按异步完成先后排卡片。
            # 进度、资料来源和业务确认卡仍及时发送，不影响确认流程。
            if view.get("evidence"):
                writer({"event": "sources", "data": view["evidence"]})
            for card in view.get("cards", []):
                writer({"event": "action", "data": card})
            if result.get("pending_action"):
                writer({"event": "action", "data": result["pending_action"]})

        if role and "agent" in result:
            message = result_message(call, result)
        else:
            message = ToolMessage(content=json.dumps(view, ensure_ascii=False), name=name,
                                  tool_call_id=call["id"])
        if ref:
            message.artifact = {**(message.artifact or {}), "evidence_ref": ref}
        return message

    async def tools_node(state, config: RunnableConfig):
        results = []
        for index, call in state["work"]:
            message = await run_one(state, call, config)
            results.append((index, message))
        return {"tool_results": results}

    return tools_node
