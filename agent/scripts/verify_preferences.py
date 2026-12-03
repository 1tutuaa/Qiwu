"""以合成买家和独立数据库运行真实模型，核对偏好表和实际商品搜索参数。"""
import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from langchain_core.messages import ToolMessage

from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config, ROOT
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.evidence import ToolEvidence
from app.commerce.persistence.preferences import ShoppingPreferences
from app.commerce.persistence.store import Store
from app.commerce.rag.index import KnowledgeIndex
from app.commerce.tools.registry import build_tools


async def verify(directory, report):
    fixture = ROOT / "eval/commerce-core/v1"
    config = replace(Config.load(), data_dir=directory, product_catalog=fixture / "products.json",
                     knowledge_dir=fixture / "knowledge", langfuse_public_key="", langfuse_secret_key="")
    model = ChatModel(config)
    store = Store(directory / "test.sqlite3")
    evidence = ToolEvidence(store)
    catalog, knowledge = ProductSearch(config), KnowledgeIndex(config)

    async def turn(owner, session, text):
        tools = build_tools(None, knowledge, store, owner, session, [], catalog=catalog)
        async with open_conversation(model, tools, [], store, owner, session, config) as chat:
            result = await chat.run(text)
        messages = result.values["messages"]
        searches, errors = [], []
        start = max(i for i, message in enumerate(messages) if message.type == "human")
        for message in messages[start:]:
            if not isinstance(message, ToolMessage):
                continue
            if message.name == "product_search_tool":
                payload = json.loads(message.content)
                if "error" in payload:
                    errors.append(payload["error"])
                else:
                    searches.append(payload["appliedSearch"])
            # 主导购也可以请搜索专家代查。用真实工具证据核对参数，两条路径采用同一断言。
            presentation = (message.artifact or {}).get("presentation", {})
            for ref in presentation.get("evidence_refs", []):
                payload = json.loads(evidence.payload(owner, session, ref))
                if "appliedSearch" in payload:
                    searches.append(payload["appliedSearch"])
        profile = ShoppingPreferences(store, owner).all()
        with store.db() as db:
            usage = db.execute("""
                SELECT json_extract(details, '$.cached_input_tokens') FROM run_events
                WHERE run_id=? AND kind='model' ORDER BY id
            """, (result.values["run_id"],)).fetchall()
        report.append({"session": session, "input": text, "text": messages[-1].content,
                       "search": searches, "search_errors": errors, "profile": profile,
                       "cached_input_tokens": [row[0] for row in usage]})
        return profile, searches

    try:
        profile, _ = await turn("sample-a", "window-a", "我平时买水杯喜欢玻璃材质。")
        assert len(profile) == 1 and "玻璃" in profile[0]["value"], "未保存明确的长期习惯"
        _, queries = await turn("sample-a", "window-b", "帮我找一款水杯。")
        assert queries and "玻璃" in queries[0].get("preferences", "") and all(not q.get("material") for q in queries), "未带入软排序"
        profile, queries = await turn("sample-a", "window-b", "这次给朋友挑水杯，必须是不锈钢。")
        assert any(q.get("material") == "不锈钢" and "玻璃" not in q.get("preferences", "") for q in queries)
        assert len(profile) == 1 and "玻璃" in profile[0]["value"], "一次送礼改变了长期记忆"
        profile, _ = await turn("sample-a", "window-b", "我以后买水杯都更喜欢不锈钢材质，之前的玻璃偏好换掉吧。")
        assert len(profile) == 1 and "不锈钢" in profile[0]["value"]
        _, queries = await turn("sample-a", "window-a", "按我现在的喜好帮我找个水杯。")
        assert queries and "不锈钢" in queries[0].get("preferences", "") and all(not q.get("material") for q in queries)
        profile, _ = await turn("sample-b", "other-account", "你记了我哪些购物偏好？")
        assert not profile and "不锈钢" not in report[-1]["text"]
        profile, _ = await turn("sample-a", "window-a", "忘掉我的水杯材质偏好吧。")
        assert not profile
        _, queries = await turn("sample-a", "window-b", "帮我挑个水杯，这次我没有特别要求。")
        # 遗忘的是材质。目录零命中后模型可能用“日常饮水”等用途改写查询，
        # 此处检查所有实际请求是否复用了旧材质，而非要求所有后续检索文本为空。
        assert queries
        for query in queries:
            assert not query.get("material")
            assert all(old not in query.get("preferences", "") for old in ("玻璃", "不锈钢"))
        profile, _ = await turn("sample-c", "global-memory", "我买任何商品都喜欢浅色。")
        assert len(profile) == 1 and profile[0]["scope"] == "ALL" and "浅色" in profile[0]["value"]
        profile, queries = await turn("sample-c", "specific-memory", "我单独对水杯更喜欢深色，以后都这样。帮我找个水杯。")
        assert len(profile) == 2
        assert queries and "深色" in queries[0].get("preferences", "") and "浅色" not in queries[0].get("preferences", "")
    finally:
        await model.close()
        await knowledge.close()
        await catalog.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    target = parser.parse_args().output
    target.parent.mkdir(parents=True, exist_ok=True)
    steps = []
    with target.open("x", encoding="utf-8") as output:
        try:
            with TemporaryDirectory() as directory:
                asyncio.run(verify(Path(directory), steps))
        except Exception as error:
            json.dump({"passed": False, "error": type(error).__name__, "steps": steps}, output, ensure_ascii=False, indent=2)
            raise
        json.dump({"passed": True, "steps": steps}, output, ensure_ascii=False, indent=2)
