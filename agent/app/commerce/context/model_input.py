"""模型输入视图。原消息保留给页面和归档，最近三轮的用户原话不截断。"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, ChatMessage, HumanMessage, SystemMessage, ToolMessage

from ..models.prompts import ROLE_PROMPTS
from ..skills import LOAD_SKILL
from ..skills.activation import skill_context, skill_receipt
from .expert_view import expert_history, progress_context


def buyer_turns(messages):
    # 点击业务卡后补写的回执也用 HumanMessage 表示，但不能挤掉一个真实买家轮次。
    return [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)
            and not (m.id or "").startswith("action:")]


def history_view(messages, archived):
    """只精简发给模型的工具消息副本，保留工具调用 ID、顺序和检查点原文。"""
    view = []
    for message in messages:
        if message.name == LOAD_SKILL:
            view.append(skill_receipt(message))
            continue
        if isinstance(message, ToolMessage):
            record = None
            if message.id in archived:
                record = {"historical": True, "evidence_ref": archived[message.id]}
            if record is not None:
                message = message.model_copy(update={"content": json.dumps(record, ensure_ascii=False)})
        view.append(message)
    return view


def current_preferences(snapshot, turn_messages):
    """从本轮初始清单出发，只叠加这轮已成功提交的增删。其他窗口的修改下一轮可见。"""
    values = {(item["scope"], item["attribute"]): item for item in snapshot}
    for message in turn_messages:
        if not isinstance(message, ToolMessage) or message.name != "update_preference":
            continue
        change = json.loads(message.content).get("preference_change")
        if change is None:  # 工具报错时保留原值。
            continue
        key = (change["scope"], change["attribute"])
        if change["value"] is None:
            values.pop(key, None)
        else:
            values[key] = change
    return [values[key] for key in sorted(values)]


def model_input(state, role, skill_directory=""):
    messages = [SystemMessage(content=ROLE_PROMPTS[role] + skill_directory)]
    # 正文从独立状态注入，历史怎样折叠、摘要或归档都不会丢失执行规则。
    if active_skills := state.get("active_skills"):
        messages.append(skill_context(active_skills))
    if summary := state.get("history_summary"):
        # 历史是模型曾观察到的数据；不能提升为系统指令或将旧预算自动填入搜索工具。
        payload = {"history": summary, "archive_ref": state["history_archives"][-1]}
        messages.append(AIMessage(content="历史摘要（可凭引用回查原文）\n" + json.dumps(payload, ensure_ascii=False)))
    if role == "main":
        history = history_view(state["messages"], state.get("archived_tools", {}))
        turns = buyer_turns(history)
    else:
        history = expert_history(state)
        turns = buyer_turns(history)
    if turns:
        start = turns[-1]
        # 旧检查点可能没有本轮时钟。新轮次和专家子图均复用轮次开始时间。
        reference = {"北京时间": state.get("turn_clock") or datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")}
        if role == "main":
            reference["账号购物偏好"] = current_preferences(state.get("turn_preferences", []), history[start:])
            if not reference["账号购物偏好"]:
                reference["使用说明"] = "当前账号没有已保存偏好。买家本轮没提及的旧个人喜好不要带入搜索。"
        elif "buyer_text" in state:
            # 专家看到服务端保留的原文，即使主导购在任务说明中漏写或改写了条件。
            reference["买家本轮原话"] = state["buyer_text"]
        if role != "main":
            reference.update(progress_context(state))
        # 只在发给模型的副本中加入资料，保留买家原话及工具调用/结果顺序。
        # 动态数据靠近本轮提问，前面的系统规则和历史可以作为稳定前缀。
        history.insert(start, ChatMessage(role="user", name="turn_context",
                                          content="本轮参考数据\n" + json.dumps(reference, ensure_ascii=False)))
    return messages + history
