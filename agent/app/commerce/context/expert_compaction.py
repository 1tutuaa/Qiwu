"""专家按完整工具批次压缩：先折叠证据，再按需更新任务进度。"""
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from ..errors import BusinessError
from ..governance.budget import estimate_input
from ..skills import LOAD_SKILL
from ..skills.activation import skill_receipt
from .compaction import summarize_batch
from .model_input import model_input
from .summary import summary_input


def folded_result(message):
    """保留一小组事实及完整证据的引用，方便下一步判断和回查。"""
    ref = (message.artifact or {}).get("evidence_ref")
    if not ref:
        return None
    data = json.loads(message.content)
    view = {"evidence_ref": ref}
    for field, keys in (("products", ("skuId", "title", "priceCents", "capacityMl")),
                        ("evidence", ("id", "title")), ("orders", ("orderId", "status"))):
        if data.get(field):
            view[field] = [{k: row[k] for k in keys if k in row} for row in data[field][:4]]
    if card := data.get("pending_action"):
        view["pending_action"] = {k: card[k] for k in ("id", "kind", "status") if k in card}
    for key in ("orderId", "status", "error", "nextCursor"):
        if key in data:
            view[key] = data[key]
    return json.dumps(view, ensure_ascii=False)


def build_expert_compactor(model, role, tools, execution, directory, *, step_limit):
    async def compact(state):
        done = {"compact_again": False}
        # 下一步只会结案时，不再花一次摘要调用。
        if not execution or state.get("stalled") or state.get("steps", 0) >= step_limit:
            return done
        limit = execution.config.input_token_limit
        trigger = int(limit * .75)

        def size(updates):
            return estimate_input(model_input({**state, **updates}, role, directory), tools)

        if size({}) < trigger:
            return done
        messages = state["messages"]
        start = state.get("summary_end", 0)
        batches = [i for i in range(start, len(messages))
                   if isinstance(messages[i], AIMessage) and messages[i].tool_calls]
        if not batches:
            return done
        # 节点只在进入子图或 collect_tools 之后运行，因此每个请求已有整批结果。
        # 通常保留最新批原貌。只有输入已超过硬上限，才允许折叠最新批。
        folded = dict(state.get("folded_tools", {}))
        update = {**done, "folded_tools": folded}
        bounds = [*batches[1:], len(messages)]
        for first, end in zip(batches, bounds):
            if first == batches[-1] and size(update) <= limit:
                break
            for msg in messages[first:end]:
                if isinstance(msg, ToolMessage) and msg.name != LOAD_SKILL and msg.id not in folded:
                    brief = folded_result(msg)
                    if brief and len(msg.content) - len(brief) >= 200:
                        folded[msg.id] = brief
            if size(update) < trigger:
                return update

        ends = bounds if size(update) > limit else bounds[:-1]
        if not ends:
            return update
        # 只总结放得下的完整批次，检查点记录进度。下一次 compact 从新游标继续。
        previous = state.get("progress_summary")
        for end in reversed(ends):
            head = []
            for msg in messages[batches[0]:end]:
                if isinstance(msg, ToolMessage) and msg.name == LOAD_SKILL:
                    content = skill_receipt(msg).content
                elif isinstance(msg, ToolMessage) and msg.id not in folded:
                    # 短工具结果的引用平时只在 artifact。摘要材料显式带上真实可回查的引用。
                    data = json.loads(msg.content)
                    ref = (msg.artifact or {}).get("evidence_ref")
                    content = json.dumps({**data, "source_evidence_ref": ref}, ensure_ascii=False)
                else:
                    content = folded.get(msg.id, msg.content)
                head.append(msg.model_copy(update={"content": content}))
            task = AIMessage(content=messages[0].content, name="expert_task")
            buyer = HumanMessage(content=state.get("buyer_text", ""), name="buyer_original")
            request = summary_input(previous, [buyer, task, *head], expert=True)
            if estimate_input(request, []) <= limit:
                break
        else:
            if size(update) > limit:
                update["compact_stop"] = "完整工具批次超出摘要窗口，已返回本次取得的证据。"
            return update

        try:
            progress = await summarize_batch(model, execution, state["run_id"], request, previous,
                                             [buyer, task, *head], label="expert_summary")
        except BusinessError as error:
            if error.code not in {"TOKEN_BUDGET", "CONTEXT_CAPACITY", "SUMMARY_INVALID"}:
                raise
            update["compact_stop"] = ("专家进度摘要未通过核验，已返回取得的证据。"
                                      if error.code == "SUMMARY_INVALID" else error.message)
            return update
        original = messages_to_dict(messages[batches[0]:end])
        ref = execution.evidence.save(execution.owner, execution.session,
                                      {"expert_batches": original, "previous_ref": state.get("batch_archive")})
        return {**update, "progress_summary": progress, "batch_archive": ref, "summary_end": end,
                "compact_again": end < len(messages)}
    return compact
