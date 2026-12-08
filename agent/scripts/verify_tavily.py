"""通过真实模型和正常会话入口验证外部搜索。默认连接真实 Tavily，报告始终写入新文件。"""
import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from app.commerce.config import Config, ROOT
from app.commerce.catalog.search import ProductSearch
from app.commerce.models.chat import ChatModel
from app.commerce.services.conversation import open_conversation
from app.commerce.persistence.store import Store
from app.commerce.rag.index import KnowledgeIndex
from app.commerce.services.presentation import visible_history
from app.commerce.tools.registry import build_tools
from app.commerce.integrations.tavily import TavilyClient
from app.commerce.tools.web_search import build_web_tools


class ObservedModel(ChatModel):
    async def reply(self, messages, tools):
        response = await super().reply(messages, tools)
        names = {tool.name for tool in tools}
        role = "main" if "ask_search_agent" in names else "expert"
        self.calls.extend({"role": role, "tool": call["name"]} for call in response.tool_calls)
        return response


async def verify(config, directory, report, tavily):
    fixture = ROOT / "eval/commerce-core/v1"
    config = replace(config, data_dir=directory, product_catalog=fixture / "products.json",
                     knowledge_dir=fixture / "knowledge", langfuse_public_key="", langfuse_secret_key="")
    model, catalog, knowledge = ObservedModel(config), ProductSearch(config), KnowledgeIndex(config)
    store = Store(directory / "shop.sqlite3")
    try:
        await tavily.start()
        report["discovery"] = tavily.status
        if tavily.status != "ready":
            return
        web_tools = build_web_tools(tavily)
        cases = [
            ("price", "查 SKU1001W 的商城目录参考价。", None),
            ("main_search", "请你直接联网查询保温杯的官方清洁建议，附网页来源。", "tavily_search"),
            ("expert_search", "请搜索专家联网查保温杯的官方清洁建议，附网页来源。", "tavily_search"),
        ]
        for title, question, expected in cases:
            model.calls = []
            events = []
            tools = build_tools(object(), knowledge, store, "synthetic", title, [], catalog=catalog, external_tools=web_tools)
            async with open_conversation(model, tools, events, store, "synthetic", title, config) as chat:
                snapshot = await chat.run(question)
            rows = visible_history(snapshot.values["messages"])
            sources = [s for s in rows[-1].get("sources", []) if s.get("source_type") == "web"]
            called = [c for c in model.calls if c["tool"].startswith("tavily_")]
            passed = bool(sources) and any(c["tool"] == expected for c in called) if expected else not called
            passed = passed and all(e["status"] == "ok" for e in events if e.get("tool", "").startswith("tavily_"))
            if title == "main_search":
                passed = passed and any(c["role"] == "main" for c in called)
                if sources:
                    cases.append(("extract", "请直接读取这个网页的正文，并根据正文说明清洁建议：" + sources[0]["source"], "tavily_extract"))
            if title == "expert_search":
                passed = passed and any(c["role"] == "expert" for c in called)
            report[title] = {"passed": passed, "calls": model.calls, "events": events,
                             "sources": [{"title": s["title"], "url": s["source"]} for s in sources],
                             "answer": rows[-1]["text"]}
    finally:
        await tavily.close()
        await model.close()
        await catalog.close()
        await knowledge.close()
    report["passed"] = all(report.get(name, {}).get("passed") for name in ("price", "main_search", "expert_search", "extract"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    target = Path(args.output)
    if target.exists():
        raise SystemExit("报告已存在，请使用新的输出文件名。")
    config = Config.load()
    report = {"mode": "real-model-and-real-tavily", "passed": False}
    if not config.tavily_api_key:
        report["blocked"] = "TAVILY_API_KEY 未配置"
    elif not config.chat_configured:
        report["blocked"] = "模型未配置"
    else:
        try:
            with TemporaryDirectory() as folder:
                asyncio.run(verify(config, Path(folder), report, TavilyClient(config)))
        except Exception as error:
            report["error"] = type(error).__name__
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS" if report["passed"] else report.get("blocked", "FAIL，请查看验证报告"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
