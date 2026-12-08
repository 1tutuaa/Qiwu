"""通过专家真实节点和检查点验证技能加载、折叠、摘要与证据交付。"""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import StateGraph, START, END

from app.commerce.agents.expert import ExpertState

from app.commerce.agents.results import collect_result
from app.commerce.agents.search_agent import build_search_agent
from app.commerce.agents.trade_agent import build_trade_agent
from app.commerce.skills import catalog as skills_module
from app.commerce.skills.catalog import discover_skills, skills_for_role
from app.commerce.config import Config
from app.commerce.context.expert_compaction import build_expert_compactor
from app.commerce.errors import BusinessError
from app.commerce.governance.budget import estimate_input
from app.commerce.governance.execution import Execution
from app.commerce.context.model_input import model_input
from app.commerce.persistence.store import Store


def batch(execution, name, data, number):
    call_id = f"call-{number}"
    ref = execution.evidence.save("buyer", "window", data)
    return [AIMessage(id=f"ai-{number}", content="", tool_calls=[{"name": name, "id": call_id, "args": {}}]),
            ToolMessage(id=f"tool-{number}", name=name, tool_call_id=call_id,
                        content=json.dumps(data, ensure_ascii=False), artifact={"evidence_ref": ref})]


def initial():
    return {"messages": [HumanMessage(id="task", content="只比较两款电饭煲")],
            "buyer_text": "两个人用，看看容量", "dispatch_id": "expert", "run_id": "run",
            "turn_clock": "2026-11-12 10:00", "steps": 0}


def test_discovery_and_role_isolation():
    directory, tools = skills_for_role("search_agent")
    assert [s.name for s in discover_skills() if "search_agent" in s.roles] == ["compare-products"]
    assert "compare-products" in directory and "资料未提供" not in directory
    selected = tools[0].invoke({"name": "compare-products"})
    assert "资料未提供" in selected["instructions"]
    main_directory, main_tools = skills_for_role("main")
    assert main_tools[0].invoke({"name": "compare-products"}) == selected
    assert "shopping-kit" in main_directory and "shopping-kit" not in directory
    assert "整套预算" in main_tools[0].invoke({"name": "shopping-kit"})["instructions"]
    with pytest.raises(BusinessError, match="没有这项"):
        tools[0].invoke({"name": "shopping-kit"})
    assert skills_for_role("trade_agent") == ("", [])
    with pytest.raises(BusinessError, match="没有这项"):
        tools[0].invoke({"name": "../compare-products/SKILL.md"})


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["search_agent", "trade_agent"])
async def test_fold_uses_no_model_and_preserves_evidence(tmp_path, role):
    exe = Execution(Store(tmp_path / "shop.db"), "buyer", "window", Config())
    state = initial()
    first = batch(exe, "get_product_detail", {"products": [{"skuId": "SKU1", "title": "电饭煲",
                                                            "description": "旧详情" * 2000}]}, 1)
    recent = batch(exe, "get_order", {"orderId": "12345", "status": "PAID"}, 2)
    state["messages"] += first + recent
    exe.config.input_token_limit = estimate_input(model_input(state, role), [])
    updates = await build_expert_compactor(None, role, [], exe, "", step_limit=4)(state)
    view = model_input({**state, **updates}, role)
    assert "progress_summary" not in updates
    assert json.loads(view[-3].content)["evidence_ref"] == first[1].artifact["evidence_ref"]
    assert view[-3].tool_call_id == "call-1" and view[-1] == recent[-1]
    assert "旧详情" in collect_result(role, state)["products"][0]["description"]


class ResumeModel:
    def __init__(self):
        self.summaries = 0
        self.inputs = []

    async def summarize(self, messages):
        self.summaries += 1
        assert "资料未提供" not in "".join(m.content for m in messages)
        return AIMessage(content=json.dumps({"task_overview": "比较电饭煲", "current_state": "已查容量",
                                             "important_discoveries": "两款颜色不同", "next_steps": "解释差异",
                                             "context_to_preserve": []}, ensure_ascii=False))

    async def reply(self, messages, tools):
        self.inputs.append(messages)
        if len(self.inputs) == 1:
            raise RuntimeError("模拟摘要提交后断开")
        return AIMessage(content="已核实 SKU1 的容量")


@pytest.mark.asyncio
async def test_resume_after_summary_keeps_skill_task_and_original_deliverables(tmp_path):
    exe = Execution(Store(tmp_path / "shop.db"), "buyer", "window", Config())
    model = ResumeModel()
    directory, skill_tools = skills_for_role("search_agent")
    skill = skill_tools[0].invoke({"name": "compare-products"})
    state = initial()
    state["messages"] += batch(exe, "load_skill", skill, 0)
    # 模拟 collect_tools 已提交的检查点：正文独立于工具消息保存。
    state["active_skills"] = {skill["skill"]: skill["instructions"]}
    state["messages"] += batch(exe, "get_product_detail",
                               {"products": [{"skuId": "SKU1", "capacityMl": 1600, "title": "电饭煲"}],
                                "evidence": [{"id": "guide", "title": "选购指南"}],
                                "pending_action": {"id": "card", "kind": "order", "status": "PENDING",
                                                   "payload": {"items": [{"skuId": "SKU1"}]}}}, 1)
    # 两次模型回复各发出六个并行调用；每个结果都很短，但总和触及阈值。
    for first in (2, 8):
        pairs = [batch(exe, "get_product_detail", {"note": f"候选{i}" + "资料" * 28}, i)
                 for i in range(first, first + 6)]
        requests = [pair[0].tool_calls[0] for pair in pairs]
        state["messages"].append(AIMessage(content="", id=f"parallel-{first}", tool_calls=requests))
        state["messages"].extend(pair[1] for pair in pairs)
    size = estimate_input(model_input(state, "search_agent", directory), skill_tools)
    exe.config.input_token_limit = int(size / .8)
    parent = StateGraph(ExpertState)
    parent.add_node("child", build_search_agent(model, [], [], exe))
    parent.add_edge(START, "child")
    parent.add_edge("child", END)
    graph = parent.compile(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "expert-test"}}
    with pytest.raises(RuntimeError, match="模拟摘要提交后断开"):
        await graph.ainvoke(state, config=cfg, durability="sync")
    count = model.summaries
    assert count >= 1
    result = await graph.ainvoke(None, config=cfg, durability="sync")
    assert model.summaries == count and model.inputs[0] == model.inputs[1]
    inputs = model.inputs[-1]
    context = json.loads(next(m.content for m in inputs if m.name == "turn_context").split("\n", 1)[1])
    assert context["买家本轮原话"] == state["buyer_text"]
    protected, = [m for m in inputs if m.name == "active_skills"]
    assert json.loads(protected.content.split("\n", 1)[1])["compare-products"] == skill["instructions"]
    assert any(m.content == "只比较两款电饭煲" for m in inputs)
    assert context["任务进度"]["next_steps"] == "解释差异"
    assert {m.tool_call_id for m in inputs if isinstance(m, ToolMessage)} == {
        c["id"] for m in inputs if isinstance(m, AIMessage) for c in m.tool_calls}
    report = collect_result("search_agent", result, exe)
    assert report["status"] == "completed" and report["products"][0]["skuId"] == "SKU1"
    assert report["cards"][0]["id"] == "card" and report["evidence"][0]["id"] == "guide"
    assert len(report["evidence_refs"]) >= 2


@pytest.mark.asyncio
async def test_oversized_protected_input_returns_partial(tmp_path):
    exe = Execution(Store(tmp_path / "shop.db"), "buyer", "window", Config(input_token_limit=300))
    state = initial()
    state["buyer_text"] = "保留的原话" * 300
    state["messages"] += batch(exe, "get_order", {"orderId": "12345", "status": "PAID"}, 1)
    result = await build_trade_agent(ResumeModel(), [], [], exe).ainvoke(state)
    report = collect_result("trade_agent", result)
    assert report["status"] == "partial" and report["evidence_refs"]


def test_catalog_and_tool_share_the_same_role_whitelist(tmp_path, monkeypatch):
    for name, role in [("comparison", "search_agent"), ("timeline", "trade_agent")]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 目录说明\nmetadata:\n  role: {role}\n---\n仅选中才看见的正文",
            encoding="utf-8",
        )
    local = discover_skills(tmp_path)
    monkeypatch.setattr(skills_module, "discover_skills", lambda: local)
    directory, tools = skills_for_role("trade_agent")
    assert "timeline" in directory and "comparison" not in directory and "才看见" not in directory
    assert tools[0].invoke({"name": "timeline"})["instructions"] == "仅选中才看见的正文"
    with pytest.raises(BusinessError):
        tools[0].invoke({"name": "comparison"})
