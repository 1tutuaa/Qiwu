"""历史关键词、摘录边界、原文续读及买家隔离，都在实际 SQLite 上验证。"""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from app.commerce.errors import BusinessError
from app.commerce.persistence.evidence import ToolEvidence
from app.commerce.persistence.history_lookup import EXCERPT_CHARS
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools


def archive(evidence, messages, *, owner="buyer", session="dialog"):
    return evidence.save(owner, session, {"messages": messages_to_dict(messages), "previous_ref": None})


@pytest.mark.asyncio
async def test_literal_lookup_returns_latest_matching_turn_and_not_other_users(tmp_path):
    store = Store(tmp_path / "s.db")
    evidence = ToolEvidence(store)
    archive(evidence, [HumanMessage(content="之前的杯子是白色")])
    archive(evidence, [HumanMessage(content="后来换的杯子多大？"), AIMessage(content="370毫升，鸢尾蓝。"),
                       HumanMessage(content="换顶帽子"), AIMessage(content="推荐遮阳帽")])
    for i in range(4):
        archive(evidence, [HumanMessage(content=f"帽子第{i}轮")])
    for owner, session in (("other", "dialog"), ("buyer", "other")):
        archive(evidence, [HumanMessage(content="杯子秘密标记")], owner=owner, session=session)
    tools = {t.name: t for t in build_evidence_tools(store, "buyer", "dialog")}
    found = await tools["search_history"].ainvoke({"query": " 杯子 "})
    hit, = found["matches"]
    assert hit["excerpt"] == "买家：后来换的杯子多大？\n导购：370毫升，鸢尾蓝。"
    assert hit["next_offset"] is None
    assert (await tools["read_tool_evidence"].ainvoke({"evidence_ref": hit["evidence_ref"]}))["content"] == hit["excerpt"]
    for term in ("装热水的东西", "秘密标记", "%", "_", "' OR 1=1 --"):
        assert not evidence.search_history("buyer", "dialog", term)["matches"]
    with pytest.raises(ValueError):
        evidence.search_history("buyer", "dialog", "  ")
    with pytest.raises(BusinessError):
        evidence.read("other", "dialog", hit["evidence_ref"])


def test_offsets_use_the_same_source_as_follow_up_read(tmp_path):
    e = ToolEvidence(Store(tmp_path / "s.db"))
    text = "帽檐🧢" * 2200 + '杯子\"%_\\' + "后文" * 650
    archive(e, [HumanMessage(content=text), AIMessage(content="已记录")])
    hit, = e.search_history("buyer", "dialog", '杯子\"%_\\')["matches"]
    assert len(hit["excerpt"]) == EXCERPT_CHARS and hit["offset"] > 3000
    assert '杯子\"%_\\' in hit["excerpt"]
    page = e.read("buyer", "dialog", hit["evidence_ref"], hit["next_offset"])
    assert hit["excerpt"] + page["content"] == ("买家：" + text + "\n导购：已记录")[hit["offset"]:]


def test_old_tool_result_is_searchable_but_lookup_responses_do_not_match_themselves(tmp_path):
    e = ToolEvidence(Store(tmp_path / "s.db"))
    original = {"products": [{"title": "玻璃量杯", "skuId": "SKU987"}]}
    ref = e.save("buyer", "dialog", original)
    # 这时只发生过一次商品查询，还没有触发过会话压缩。
    assert e.search_history("buyer", "dialog", "玻璃量杯")["matches"][0]["evidence_ref"] == ref
    e.save("buyer", "dialog", {"matches": [{"excerpt": "回查回声"}], "historical": True})
    e.save("buyer", "dialog", {"evidence_ref": ref, "content": "翻页回声"})
    assert not e.search_history("buyer", "dialog", "回声")["matches"]
    archive(e, [HumanMessage(content="核实商品"),
                ToolMessage(name="product_search_tool", tool_call_id="search", content="仅展示简版",
                            artifact={"evidence_ref": ref})])
    archive(e, [HumanMessage(content="复查之前记录"),
                ToolMessage(name="search_history", tool_call_id="lookup", content="玻璃量杯：假命中")])
    hit, = e.search_history("buyer", "dialog", "玻璃量杯")["matches"]
    assert hit["evidence_ref"] == ref and json.loads(hit["excerpt"]) == original
    assert not e.search_history("buyer", "dialog", "假命中")["matches"]
