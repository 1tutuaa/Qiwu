"""真实模型通过正常会话入口连续对话，记录摘要、模型原始搜索参数及商品命中。"""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.store import Store
from app.commerce.tools.catalog import build_catalog_tools


async def run(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.touch(exist_ok=False)
    report = {"turns": [], "summaries": [], "passed": False}

    class ObservedModel(ChatModel):
        async def summarize(self, messages):
            response = await super().summarize(messages)
            report["summaries"].append({"model": response.response_metadata["model"], "result": json.loads(response.content)})
            return response

        async def reply(self, messages, tools):
            response = await super().reply(messages, tools)
            turn["models"].append(response.response_metadata["model"])
            turn["search_calls"].extend(c["args"] for c in response.tool_calls if c["name"] == "product_search_tool")
            return response

    class ObservedCatalog(ProductSearch):
        async def search(self, query, category, filters, after="", product_type="", *, preferences=""):
            result = await super().search(query, category, filters, after, product_type, preferences=preferences)
            turn["search_results"].append({"filters": filters, "skus": [p["skuId"] for p in result["products"]]})
            return result

    c = Config.load()
    c.local_embedding_dir = c.local_embedding_dir or c.data_dir / "models" / "bge-small-zh-v1.5"
    with TemporaryDirectory() as tmp:
        c.data_dir = Path(tmp)
        store = Store(c.data_dir / "shop.db")
        catalog = ObservedCatalog(c)
        model = ObservedModel(c)
        tools = build_catalog_tools(catalog, store, "demo", "long-dialog")
        turn = {}

        async def chat(text):
            nonlocal turn
            turn = {"input": text, "search_calls": [], "search_results": [], "models": []}
            report["turns"].append(turn)
            # 每一轮重开 SQLite checkpointer，避免进程内变量掩盖恢复问题。
            async with open_conversation(model, tools, [], store, "demo", "long-dialog", c) as conversation:
                state = (await conversation.run(text)).values
            turn["reply"] = str(state["messages"][-1].content)
            turn["raw_turns"] = sum(m.type == "human" for m in state["messages"])
            turn["archives"] = len(state.get("history_archives", []))
            return state

        try:
            await catalog.start()
            first = "我先选毛巾，预算137元，只要纯棉。先记下需求，这一轮不用搜索。"
            await chat(first)
            # 填充轮也通过真实主图，内容为合成笔记。不给后面的模型重复提示预算。
            for n in range(1, 25):
                notes = "\n".join(f"记录{n}-{i}：毛巾用于洗漱，放在通风处晾干，和家人用品分开放。"
                                  for i in range(36))
                state = await chat(f"这是我第{n}组使用场景笔记，只回复“已记下”，不用检索或复述。\n{notes}")
                if state.get("history_summary"):
                    break
            assert state.get("history_summary") and all(m.content != first for m in state["messages"])
            assert "137" in json.dumps(state["history_summary"])
            await chat("最早我给毛巾的预算是多少？只回顾，不搜索。")
            assert "137" in turn["reply"]
            await chat("现在想买水壶，帮我实际搜索水壶并展示一款。")
            assert turn["search_calls"] and all(c.get("maxPriceCents") is None and
                "137" not in str(c) and "纯棉" not in str(c) for c in turn["search_calls"]), turn
            assert any("SKU1002" in r["skus"] for r in turn["search_results"]), turn
            await chat("水壶也沿用我最早买毛巾时的预算，按这个预算重新搜索水壶并展示结果。")
            assert turn["search_calls"] and all(c.get("maxPriceCents") == 13700 and "纯棉" not in str(c)
                                                for c in turn["search_calls"]), turn
            assert any("SKU1002" in r["skus"] for r in turn["search_results"]), turn
            report["passed"] = True
        finally:
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
            await model.close()
            await catalog.close()
    print("PASS: summarized long conversation, recalled scoped budget, actual search calls checked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    asyncio.run(run(parser.parse_args().output))
