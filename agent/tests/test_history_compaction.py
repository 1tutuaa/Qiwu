import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.commerce.config import Config
from app.commerce.context.compaction import build_compactor
from app.commerce.context.summary import checked_summary
from app.commerce.errors import BusinessError
from app.commerce.governance.execution import Execution
from app.commerce.context.model_input import history_view, model_input
from app.commerce.governance.budget import estimate_input
from app.commerce.services.conversation import open_conversation
from app.commerce.persistence.store import Store
from app.commerce.services.chat import ChatService


FIRST = "我先选毛巾，预算137元。"
SUMMARY = {"task_overview": "历史选购毛巾", "current_state": "", "important_discoveries": "",
           "next_steps": "", "context_to_preserve": [FIRST]}


def old_turns():
    result = []
    for i in range(10):
        result.extend([HumanMessage(id=f"q{i}", content=FIRST if not i else f"第{i}轮"),
                       AIMessage(id=f"a{i}", content="z" * 850)])
    return result


class SummaryModel:
    def __init__(self, summaries):
        self.summaries = list(summaries)
        self.inputs = []

    async def summarize(self, messages):
        return AIMessage(content=json.dumps(self.summaries.pop(0), ensure_ascii=False))

    async def reply(self, messages, tools):
        self.inputs.append(messages)
        return AIMessage(content="已收到")


@pytest.mark.asyncio
async def test_archiving_alone_is_enough_and_keeps_pair_and_recent_raw(tmp_path):
    store = Store(tmp_path / "demo.db")
    exe = Execution(store, "buyer", "session", Config(input_token_limit=7000))
    payload = {"products": [{"description": "长" * 3500}]}
    ref = exe.evidence.save("buyer", "session", payload)
    old = ToolMessage(id="old-result", name="search", tool_call_id="s", content=json.dumps(payload, ensure_ascii=False),
                      artifact={"evidence_ref": ref})
    messages = [HumanMessage(id="h", content="查毛巾"),
                AIMessage(id="a", content="", tool_calls=[{"id": "s", "name": "search", "args": {}}]), old,
                AIMessage(id="done", content="收到")]
    for i in range(3):
        messages += [HumanMessage(id=f"h{i}", content=f"追问{i}"), AIMessage(id=f"r{i}", content="收到")]
    # 构造“原文超限、收起工具后可放入”的窗口，不依赖系统提示词的固定长度。
    state = {"messages": messages, "run_id": "r"}
    before = estimate_input(model_input(state, "main"), [])
    after = estimate_input(model_input({**state, "archived_tools": {old.id: ref}}, "main"), [])
    exe.config.input_token_limit = int((before + after) / (2 * .75))
    result = await build_compactor(SummaryModel([]), [], exe)(state)
    assert result["archived_tools"] == {"old-result": ref} and "history_summary" not in result
    projected = history_view(messages, result["archived_tools"])
    assert projected[2].tool_call_id == projected[1].tool_calls[0]["id"]
    assert json.loads(projected[2].content)["evidence_ref"] == ref
    assert json.loads(exe.evidence.payload("buyer", "session", ref)) == payload
    assert projected[-6:] == messages[-6:] and messages[2].content == old.content


@pytest.mark.asyncio
async def test_rejected_summary_rolls_back_then_resume_preserves_originals_and_page(tmp_path):
    store = Store(tmp_path / "demo.db")
    bad = {**SUMMARY, "context_to_preserve": ["我买水壶预算137元。"]}
    model = SummaryModel([bad, bad])
    old = old_turns()
    # 这个测试验证摘要回滚和恢复，不应因系统提示词增长而提前停在容量保护。
    # 用真实主图工具 schema 估算“摘要后可容纳、摘要前需压缩”的窗口。
    from app.commerce.skills.catalog import skills_for_role
    from app.commerce.agents.roles import build_expert_tools
    directory, skill_tools = skills_for_role("main")
    tools = [*skill_tools, *build_expert_tools(None, None)]
    recent = [*old[-4:], HumanMessage(content="现在看看水壶")]
    compacted = {"messages": recent, "history_summary": SUMMARY, "history_archives": ["fixture"]}
    limit = estimate_input(model_input(compacted, "main", directory), tools) + 1500
    config = Config(input_token_limit=limit)
    assert estimate_input(model_input({"messages": [*old, recent[-1]]}, "main", directory), tools) > limit * .75
    async with open_conversation(model, [], [], store, "buyer", "same-session", config) as chat:
        await chat.graph.aupdate_state(chat.config, {"messages": old}, as_node="model")
        with pytest.raises(BusinessError) as err:
            await chat.run("现在看看水壶")
        assert err.value.code == "SUMMARY_INVALID"
        snap = await chat.snapshot()
        assert snap.next == ("compact",) and snap.values["messages"][0].content == FIRST
        assert not snap.values.get("history_summary") and not snap.values.get("history_archives")

    class Interrupted(SummaryModel):
        async def reply(self, messages, tools):
            raise RuntimeError("摘要已经提交，这次业务调用中断")

    async with open_conversation(Interrupted([SUMMARY]), [], [], store, "buyer", "same-session", config) as chat:
        with pytest.raises(RuntimeError):
            await chat.run(None)
        assert (await chat.snapshot()).next == ("model",)
    restored = SummaryModel([])
    async with open_conversation(restored, [], [], store, "buyer", "same-session", config) as chat:
        snap = await chat.run(None)
        assert snap.values["history_summary"] == SUMMARY
        # 当前轮及之前两个完整轮次仍用原消息；先前的轮次已进入归档，不会重发原长文。
        assert [m.id for m in snap.values["messages"][:4]] == ["q8", "a8", "q9", "a9"]
        assert FIRST in restored.inputs[0][1].content
        page = ChatService(SimpleNamespace(store=store)).transcript(snap, "buyer", "same-session")
        assert [r["text"] for r in page] == [m.content for m in old] + ["现在看看水壶", "已收到"]


def test_merging_summary_uses_previous_quotes_and_rejects_invented_sku():
    assert checked_summary(json.dumps(SUMMARY), SUMMARY, []) == SUMMARY
    with pytest.raises(ValueError, match="SKU"):
        checked_summary(json.dumps({**SUMMARY, "current_state": "SKU99999"}), SUMMARY, [])
