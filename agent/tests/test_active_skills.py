"""验证已激活正文跨轮、压缩、重启后仍完整可用，同时保持作用域隔离。"""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.commerce.skills.catalog import skills_for_role
from app.commerce.config import Config
from app.commerce.context.compaction import build_compactor
from app.commerce.governance.budget import estimate_input
from app.commerce.governance.execution import Execution
from app.commerce.context.model_input import model_input
from app.commerce.services.conversation import open_conversation
from app.commerce.persistence.store import Store
from test_expert_workflow import AUTH, SESSION, ScriptedModel, assign, call, invoke
from test_commerce import make_client
from test_history_compaction import FIRST, SUMMARY, old_turns


def protected_skills(messages):
    blocks = [m for m in messages if m.name == "active_skills"]
    assert len(blocks) <= 1
    return json.loads(blocks[0].content.split("\n", 1)[1]) if blocks else {}


def test_parallel_activations_failure_and_session_isolation(tmp_path):
    model = ScriptedModel([
        invoke(call("load_skill", {"name": "compare-products"}, "compare"),
               call("load_skill", {"name": "shopping-kit"}, "kit")),
        AIMessage(content="请补充商品。"),
        invoke(call("load_skill", {"name": "missing-skill"}, "bad")),
        AIMessage(content="沿用现有步骤。"),
        AIMessage(content="新窗口。"),
    ])
    client, _, _ = make_client(tmp_path, model)
    for session, question in [(SESSION, "比较并配套"), (SESSION, "继续"), ("new-window", "你好")]:
        assert client.post("/shop-agent/chat", headers=AUTH,
                           json={"session_id": session, "message": question}).status_code == 200
    expected = {name: skills_for_role("main")[1][0].invoke({"name": name})["instructions"]
                for name in ("compare-products", "shopping-kit")}
    for index in (1, 2, 3):
        assert protected_skills(model.seen[index][0]) == expected
    assert not protected_skills(model.seen[4][0])
    error = next(m for m in model.seen[3][0] if isinstance(m, ToolMessage) and m.tool_call_id == "bad")
    assert json.loads(error.content)["error"] == "SKILL_UNAVAILABLE"


def test_expert_activates_body_without_leaking_it_to_parent_or_next_task(tmp_path):
    model = ScriptedModel([
        invoke(assign("search_agent", "比较商品", "expert1")),
        invoke(call("load_skill", {"name": "compare-products"}, "read")),
        AIMessage(content="缺少具体商品。"),
        AIMessage(content="请指定商品。"),
        invoke(assign("search_agent", "另一项任务", "expert2")),
        AIMessage(content="请补充条件。"),
        AIMessage(content="请补充条件。"),
    ])
    client, _, _ = make_client(tmp_path, model)
    for question in ("请专家比较商品", "另一项任务"):
        assert client.post("/shop-agent/chat", headers=AUTH,
                           json={"session_id": SESSION, "message": question}).status_code == 200
    assert set(protected_skills(model.seen[2][0])) == {"compare-products"}
    for index in (0, 1, 3, 4, 5, 6):
        assert not protected_skills(model.seen[index][0])


@pytest.mark.asyncio
async def test_main_skill_survives_summary_and_sqlite_restart(tmp_path):
    store = Store(tmp_path / "shop.db")
    config = Config(input_token_limit=15000)
    body = skills_for_role("main")[1][0].invoke({"name": "compare-products"})["instructions"]
    loader = ScriptedModel([
        invoke(call("load_skill", {"name": "compare-products"}, "load")),
        RuntimeError("加载已提交后断开"),
    ])
    async with open_conversation(loader, [], [], store, "buyer", "window", config) as chat:
        with pytest.raises(RuntimeError, match="加载已提交"):
            await chat.run("比较两件商品")
        assert (await chat.snapshot()).values["active_skills"] == {"compare-products": body}

    class SummarizingModel(ScriptedModel):
        def __init__(self):
            super().__init__([AIMessage(content="请补充条件。"), AIMessage(content="继续比较。")])
            self.summary_requests = []

        async def summarize(self, messages):
            self.summary_requests.append(messages)
            # 摘要只处理历史事实，完整步骤不能被送进去生成替代摘要。
            assert "资料未提供" not in "".join(m.content for m in messages)
            return AIMessage(content=json.dumps(SUMMARY, ensure_ascii=False))

    model = SummarizingModel()
    async with open_conversation(model, [], [], store, "buyer", "window", config) as chat:
        restored = await chat.run(None)
        assert not restored.next
        assert protected_skills(model.seen[0][0]) == {"compare-products": body}
        await chat.graph.aupdate_state(chat.config, {"messages": old_turns()}, as_node="model")
        compacted = await chat.run("更关注容量，继续刚才的比较")
        assert model.summary_requests
        assert compacted.values["active_skills"] == {"compare-products": body}
        assert not any(m.name == "load_skill" for m in compacted.values["messages"])
        assert protected_skills(model.seen[-1][0]) == {"compare-products": body}
        archive = Execution(store, "buyer", "window", config).evidence.payload(
            "buyer", "window", compacted.values["history_archives"][0])
        assert "资料未提供" in archive

    # 再次打开 SQLite 会话，原工具消息已归档，仍不需要重新读取文件。
    next_model = SummarizingModel()
    async with open_conversation(next_model, [], [], store, "buyer", "window", config) as chat:
        await chat.run("再补充一下")
    assert protected_skills(next_model.seen[0][0]) == {"compare-products": body}


@pytest.mark.asyncio
async def test_tool_folding_keeps_full_active_body_and_accounts_for_its_size(tmp_path):
    exe = Execution(Store(tmp_path / "shop.db"), "buyer", "window", Config())
    body = "必须核对尺寸；不能猜测。\n" * 100
    skill = ToolMessage(id="skill", name="load_skill", tool_call_id="s", content=json.dumps(
        {"skill": "compare-products", "instructions": body}, ensure_ascii=False))
    data = {"description": "旧商品描述" * 3000}
    ref = exe.evidence.save("buyer", "window", data)
    result = ToolMessage(id="product", name="get_product_detail", tool_call_id="p",
                         content=json.dumps(data, ensure_ascii=False), artifact={"evidence_ref": ref})
    messages = [HumanMessage(content=FIRST),
                invoke(call("load_skill", {}, "s"), call("get_product_detail", {}, "p")),
                skill, result, AIMessage(content="已查到")]
    for i in range(3):
        messages += [HumanMessage(content=f"继续{i}"), AIMessage(content="收到")]
    state = {"messages": messages, "run_id": "run", "active_skills": {"compare-products": body}}
    before = estimate_input(model_input(state, "main"), [])
    after = estimate_input(model_input({**state, "archived_tools": {"product": ref}}, "main"), [])
    exe.config.input_token_limit = int((before + after) / (2 * .75))
    update = await build_compactor(None, [], exe)(state)
    assert update["archived_tools"] == {"product": ref}
    view = model_input({**state, **update}, "main")
    assert protected_skills(view) == {"compare-products": body}
    assert estimate_input(view, []) > estimate_input([m for m in view if m.name != "active_skills"], [])
    assert json.loads(skill.content)["instructions"] == body


@pytest.mark.asyncio
async def test_protected_body_over_capacity_stops_without_truncating(tmp_path):
    from app.commerce.graph.model_step import model_step

    body = "完整执行规则" * 1000
    exe = Execution(Store(tmp_path / "shop.db"), "buyer", "window", Config(input_token_limit=500))
    state = {"messages": [HumanMessage(content="继续")], "active_skills": {"example": body}}

    async def forbidden_call(*args):
        raise AssertionError("超出输入上限不应发起模型调用")

    result = await model_step(state, "main", [], exe, forbidden_call, step_limit=6)
    assert "材料过多" in result["messages"][0].content
    assert protected_skills(model_input(state, "main")) == {"example": body}
