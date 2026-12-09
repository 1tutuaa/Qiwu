"""真实模型对照实验。两种问法从同一份 SQLite 快照开始，避免上一问的答案泄入下一问。"""
import argparse
import asyncio
import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from langchain_core.messages import ToolMessage, convert_to_openai_messages

from app.commerce.bootstrap import create_app
from app.commerce.config import Config
from app.commerce.models.chat import ChatModel
from app.commerce.services.conversation import open_conversation
from app.commerce.persistence.evidence import ToolEvidence
from app.commerce.persistence.store import Store
from app.commerce.tools.evidence import build_evidence_tools


OWNER, SESSION = "1001", "old-cup-demo"
FIRST = "我的杯子是雾蓝色，容量370毫升，底部有一圈铜线。先记下，只回复收到。"


async def run(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.touch(exist_ok=False)
    report = {"hat_turns": 0, "branches": {}, "passed": False}
    trace = None

    class Observer(ChatModel):
        async def reply(self, messages, tools):
            # 取送入真实模型的 ToolMessage.content；包含 JSON 包装，不把摘录长度冒充输入总量。
            if trace is not None:
                pages = []
                for m in messages:
                    if not isinstance(m, ToolMessage) or m.name not in {"search_history", "read_tool_evidence"}:
                        continue
                    wire = convert_to_openai_messages([m])[0]["content"]
                    pages.append({"id": m.id, "call_id": m.tool_call_id, "tool": m.name, "chars": len(wire),
                                  "utf8_bytes": len(wire.encode("utf8")), "body": json.loads(wire)})
                trace["model_inputs"].append(pages)
            reply = await super().reply(messages, tools)
            if trace is not None:
                trace["calls"].extend({"call_id": c["id"], "tool": c["name"], "args": c["args"]} for c in reply.tool_calls)
                trace["model"] = reply.response_metadata.get("model")
            return reply

    config = Config.load()
    if config.java_url.rstrip("/") not in {"http://127.0.0.1:8080", "http://127.0.0.1:18080"}:
        raise ValueError("联调账号仅用于本机演示 Java")
    config.local_embedding_dir = config.local_embedding_dir or config.data_dir / "models" / "bge-small-zh-v1.5"
    model = Observer(config)
    try:
        with TemporaryDirectory() as tmp:
            seed = Path(tmp) / "seed"
            seed.mkdir()
            store = Store(seed / "sessions.sqlite3")
            tools = build_evidence_tools(store, OWNER, SESSION)
            async with open_conversation(model, tools, [], store, OWNER, SESSION, config) as chat:
                await chat.run(FIRST)
                for i in range(1, 23):
                    notes = "\n".join(f"笔记{i}-{j}：这顶帽子重点看帽檐宽度、遮阳角度、帽围调节和收纳折痕。"
                                      for j in range(26))
                    state = (await chat.run(f"第{i}轮试戴帽子的笔记，只回复收到，不复述或调用工具。\n{notes}")).values
                    report["hat_turns"] = i
                    if i >= 12 and state.get("history_archives") and all(m.content != FIRST for m in state["messages"]):
                        break
                assert state.get("history_archives") and all(m.content != FIRST for m in state["messages"])
                report["archive_count"] = len(state["history_archives"])
                evidence = ToolEvidence(store)
                report["archived_chars"] = sum(len(evidence.payload(OWNER, SESSION, ref)) for ref in state["history_archives"])
                summary = json.dumps(state["history_summary"], ensure_ascii=False)
                # 受控构造“摘要遗漏杯子”。仅当真实摘要提及它时，在临时测试快照中隐去这些线索；
                # 原始归档保持原样。两条分支看见完全相同的帽子摘要和近期原话。
                masked = any(s in summary for s in ("杯", "雾蓝", "370", "铜线"))
                report["masked_summary_in_fixture"] = masked
                if masked:
                    await chat.graph.aupdate_state(chat.config, {"history_summary": {
                        "task_overview": "买家在比较帽子", "current_state": "已读试戴笔记",
                        "important_discoveries": "", "next_steps": "", "context_to_preserve": []}}, as_node="model")

            find = next(t for t in tools if t.name == "search_history")
            async with httpx.AsyncClient(timeout=15, trust_env=False) as java:
                login = await java.post(config.java_url + "/api/auth/login", json={"userId": int(OWNER)})
                headers = {"Authorization": "Bearer " + login.json()["data"]["token"]}
            for key, term, question in (
                ("original", "杯子", "之前说的杯子是什么颜色、多大？帮我查一下当时的聊天原话。"),
                ("paraphrase", "装热水的东西", "之前说过那个装热水的东西，是什么颜色、多大？帮我查一下当时的聊天原话。"),
            ):
                # 原样传词与真实模型自主选词分别测量，避免把模型改写算成 SQLite 的语义命中。
                literal = await find.ainvoke({"query": term})
                assert bool(literal["matches"]) == (key == "original")
                branch = Path(shutil.copytree(seed, Path(tmp) / key))
                trace = report["branches"][key] = {"question": question, "literal_query": term,
                    "literal_result": literal, "calls": [], "model_inputs": []}
                # 正式 /chat 入口会注册全部业务工具，验证模型面对商品目录、知识和聊天历史时的实际选择。
                # 应用生命周期单独关闭该分支的真实客户端；最初的模型只负责生成种子对话。
                branch_config = replace(config, data_dir=branch)
                app = create_app(branch_config, model=Observer(branch_config))
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://lookup-demo", headers=headers
                ) as client:
                    response = await client.post("/shop-agent/chat", json={"session_id": SESSION, "message": question})
                    response.raise_for_status()
                    answer = response.json()["text"]
                trace["answer"] = answer
                pages = {p["id"]: p for step in trace["model_inputs"] for p in step}
                trace["new_tool_chars"] = sum(p["chars"] for p in pages.values())
                trace["new_tool_utf8_bytes"] = sum(p["utf8_bytes"] for p in pages.values())
                trace["tool_chars_each_model_call"] = [sum(p["chars"] for p in step) for step in trace["model_inputs"]]
                hits = [m for p in pages.values() for m in p["body"].get("matches", [])]
                assert pages and any(c["tool"] == "search_history" for c in trace["calls"])
                if key == "original" or hits:
                    assert any("370" in h["excerpt"] for h in hits) and "370" in answer and "雾蓝" in answer
                else:
                    assert "370" not in answer and "雾蓝" not in answer
            report["passed"] = True
    finally:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
        await model.close()
    print("PASS: literal SQLite and live model lookup results recorded separately")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    asyncio.run(run(parser.parse_args().output))
