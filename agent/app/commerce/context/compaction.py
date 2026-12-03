"""主图的独立压缩节点。先收起已读工具，再按完整买家轮次生成可回查的摘要。"""
import time

from langchain_core.messages import HumanMessage, RemoveMessage, ToolMessage, messages_to_dict

from ..errors import BusinessError
from ..governance.budget import estimate_input
from ..graph.history import buyer_turns, history_view, model_input
from .summary import checked_summary, summary_input


async def summarize_batch(model, execution, run, request, previous, original, *, label="history_summary"):
    # 模型可能返回 JSON 但字段类型错误，或把自己概括的话当成买家原话。允许修正一次，
    # 两次调用均计价；任一供应商故障直接向上传递，此处不重放未知的网络请求。
    for attempt in range(2):
        estimate = estimate_input(request, [])
        if estimate > execution.config.input_token_limit:
            raise BusinessError("CONTEXT_CAPACITY", "摘要请求超出安全窗口，原文已保留。")
        call = execution.ledger.reserve(run, execution.owner, execution.session, estimate + 1800,
                                        execution.config.token_budget, max_calls=12)
        started = time.monotonic()
        response = None
        status = "error"
        try:
            response = await model.summarize(request)
            try:
                summary = checked_summary(response.content, previous, original)
            except ValueError as error:
                if attempt:
                    raise BusinessError("SUMMARY_INVALID", "摘要仍未通过核验，原文已保留，可继续上次回答。") from error
                request = [*request, HumanMessage(content="重新生成完整 JSON。四个叙述字段只能填字符串；"
                           "context_to_preserve 逐字复制买家原句，不改标点；SKU 仅能出自材料。")]
                continue
            status = "ok"
            return summary
        finally:
            elapsed = int((time.monotonic() - started) * 1000)
            execution.ledger.settle(call, getattr(response, "usage_metadata", None), elapsed)
            execution.ledger.event(run, "model", label, status, elapsed, input_estimate=estimate)


def build_compactor(model, tools, execution, skill_directory=""):
    async def compact(state):
        done = {"compact_again": False}
        if not execution:
            return done
        limit = execution.config.input_token_limit
        trigger = int(limit * .75)
        messages = state["messages"]
        turns = buyer_turns(messages)
        if len(turns) <= 3 or estimate_input(model_input(state, "main", skill_directory), tools) < trigger:
            return done
        # 分层压缩策略：保护当前轮及最近两轮，所有切点均落在真实 HumanMessage 之前。
        boundary = turns[-3]
        archived = dict(state.get("archived_tools", {}))
        evidence, owner, session = execution.evidence, execution.owner, execution.session
        for msg in messages[:boundary]:
            if (not isinstance(msg, ToolMessage) or msg.name == "load_skill"
                    or msg.id in archived or len(str(msg.content)) < 1000):
                continue
            artifact = msg.artifact or {}
            ref = artifact.get("evidence_ref")
            if not ref:
                # 主图的专家交接含完整展示数据；普通工具已有完整原始证据，可直接复用引用。
                value = artifact.get("presentation")
                ref = evidence.save(owner, session, value if value is not None else {"text": msg.content})
            archived[msg.id] = ref
        folded_input = model_input({**state, "archived_tools": archived}, "main", skill_directory)
        if estimate_input(folded_input, tools) < trigger:
            return {**done, "archived_tools": archived}

        previous = state.get("history_summary")
        # 摘要请求也受同一输入上限约束。单次放不下时分批提交，重启从最近成功的一批继续。
        cuts = turns[1:-2]
        # 摘要只接收 Skill 加载回执；完整正文已独立保存在 active_skills。
        view = history_view(messages[:boundary], archived)
        while cuts:
            end = cuts[-1]
            request = summary_input(previous, view[:end])
            estimate = estimate_input(request, [])
            if estimate <= limit:
                break
            cuts = cuts[:len(cuts) // 2]
        else:
            raise BusinessError("CONTEXT_CAPACITY", "一个完整旧轮次已超出摘要窗口，原文已保留。")

        summary = await summarize_batch(model, execution, state["run_id"], request, previous, messages[:end])

        refs = state.get("history_archives", [])
        ref = evidence.save(owner, session, {"messages": messages_to_dict(messages[:end]),
                                            "previous_ref": refs[-1] if refs else None})
        removed = [RemoveMessage(id=m.id) for m in messages[:end]]
        for msg in removed:
            archived.pop(msg.id, None)
        # 摘要、引用、移除的原文同时进入一个图检查点；生成或校验失败时原状态不变。
        return {"history_summary": summary, "history_archives": [*refs, ref], "messages": removed,
                "archived_tools": archived, "compact_again": end < boundary}
    return compact
