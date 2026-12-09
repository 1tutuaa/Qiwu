"""按角色发现本地 skill。模型可见的目录与 load_skill 的白名单来自同一个索引。"""
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Annotated

import yaml
from langchain_core.tools import tool
from pydantic import Field

from ..config import ROOT
from ..errors import BusinessError
from . import LOAD_SKILL


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    roles: tuple[str, ...]
    path: Path


def read_header(stream):
    if stream.readline().strip() != "---":
        raise ValueError("SKILL.md 缺少 YAML 文件头")
    lines = []
    for line in stream:
        if line.strip() == "---":
            return yaml.safe_load("".join(lines))
        lines.append(line)
    raise ValueError("SKILL.md 的文件头缺少结束标记")


@cache
def discover_skills(root=ROOT / "skills"):
    skills = []
    for path in sorted(root.glob("*/SKILL.md")):
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"skill 文件超出目录：{path.name}")
        with path.open(encoding="utf-8") as stream:
            header = read_header(stream)
        name = header["name"]
        if name != path.parent.name or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ValueError(f"skill 名称与目录不符：{path}")
        # 一个文件可以供多个角色使用。文件头用逗号列出角色，正文仍只有一份。
        role_names = header["metadata"]["role"]
        if not isinstance(role_names, str):
            raise ValueError(f"skill 的 role 应为逗号分隔的角色名：{name}")
        roles = tuple(role.strip() for role in role_names.split(","))
        description = header["description"]
        if not set(roles) <= {"main", "search_agent", "trade_agent"}:
            raise ValueError(f"skill 包含未知角色：{name} {roles}")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"skill 缺少用途说明：{name}")
        skills.append(Skill(name, description.strip(), roles, path))
    return tuple(skills)


def skills_for_role(role):
    """用同一份角色清单生成模型可见的目录和工具实际能读取的文件。"""
    allowed = {skill.name: skill for skill in discover_skills() if role in skill.roles}
    if not allowed:
        return "", []

    @tool(LOAD_SKILL)
    def load_skill(name: Annotated[str, Field(description="从本角色的可用 skill 目录中选择名称。")]) -> dict:
        """读取指定 skill 的完整步骤，以便继续执行当前任务。"""
        skill = allowed.get(name)
        if skill is None:
            raise BusinessError("SKILL_UNAVAILABLE", "本角色没有这项 skill，请核对目录。")
        with skill.path.open(encoding="utf-8") as stream:
            read_header(stream)
            body = stream.read().strip()
        if not body:
            raise BusinessError("SKILL_EMPTY", "这项 skill 尚未提供操作步骤。")
        return {"skill": name, "instructions": body}

    entries = [f"- {skill.name}：{skill.description}" for skill in allowed.values()]
    directory = ("\n可用 skill（按需读取流程）\n"
                 "选择业务工具前，先将自己承担的交付目标与下面的用途匹配。对命中的目标，第一步调用 "
                 "load_skill(name=目录中的名称)，读完步骤再查询或分工。其他独立目标可以并行。"
                 "active_skills 中已有完整正文时直接复用，无需重复加载；是否采用仍按当前目标匹配。"
                 "整个任务交给专家时直接委派，由承担任务的专家选择。\n")
    return directory + "\n".join(entries), [load_skill]
