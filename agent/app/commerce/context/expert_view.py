"""专家只精简发给模型的视图。原始消息留给检查点恢复及最终证据汇总。"""
from langchain_core.messages import HumanMessage
from ..skills import LOAD_SKILL
from ..skills.activation import skill_receipt


def expert_history(state):
    messages = state["messages"]
    end = state.get("summary_end", 0)
    active = [m for m in messages[:end] if isinstance(m, HumanMessage)] + messages[end:]
    folded = state.get("folded_tools", {})
    view = []
    for message in active:
        if message.name == LOAD_SKILL:
            message = skill_receipt(message)
        elif message.id in folded:
            message = message.model_copy(update={"content": folded[message.id]})
        view.append(message)
    return view


def progress_context(state):
    """返回任务进度与原文引用；Skill 正文由主图和专家共用的输入逻辑注入。"""
    if not state.get("summary_end"):
        return {}
    return {"任务进度": state["progress_summary"], "旧批次原文引用": state["batch_archive"]}
