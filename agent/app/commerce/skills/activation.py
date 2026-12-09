"""Skill 正文独立于可压缩历史保存；工具消息只在模型输入副本中去重。"""
import json

from langchain_core.messages import SystemMessage, ToolMessage

from . import LOAD_SKILL


def loaded_skill(message):
    """只接受 load_skill 的成功结果，失败结果不能激活或覆盖已有正文。"""
    if not isinstance(message, ToolMessage) or message.name != LOAD_SKILL:
        return None
    data = json.loads(message.content)
    if (not data.get("error") and isinstance(data.get("skill"), str)
            and isinstance(data.get("instructions"), str) and data["instructions"].strip()):
        return data
    return None


def skill_receipt(message):
    """正文已随 collect_tools 写进 active_skills，这里仅保留工具调用回执。

    不修改原始 ToolMessage，也不调用摘要模型。完整正文统一由 skill_context
    注入一次；即使这条回执日后随历史归档，执行规则仍在检查点中。
    """
    data = loaded_skill(message)
    if data is None:
        return message
    return message.model_copy(update={"content": json.dumps(
        {"skill": data["skill"], "status": "active", "instructions_location": "active_skills"},
        ensure_ascii=False,
    )})


def skill_context(active_skills):
    """每次调用模型时完整注入已激活正文，仍参与输入大小和预算估算。"""
    return SystemMessage(name="active_skills", content=(
        "已激活的 Skill 完整执行规则（按当前任务的适用范围使用；已加载的正文可直接复用）\n"
        + json.dumps(active_skills, ensure_ascii=False)
    ))
