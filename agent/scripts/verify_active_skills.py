"""真实模型验证 Skill 正文跨轮与压缩保护；只使用隔离会话和合成历史。"""
import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from app.commerce.agents.search_agent import build_search_agent
from app.commerce.agents.skills import skills_for_role
from app.commerce.config import Config
from app.commerce.governance.execution import Execution
from app.commerce.models.chat import ChatModel
from app.commerce.persistence.checkpoints import open_conversation
from app.commerce.persistence.store import Store


class ObservedModel:
    """观测实际发给供应商的输入；报告只保存合成回答和核验结果。"""
    def __init__(self, model, report, expected):
        self.model, self.report, self.expected = model, report, expected
        self.inputs = []

    async def reply(self, messages, tools):
        self.inputs.append(messages)
        blocks = [m for m in messages if m.name == "active_skills"]
        assert len(blocks) <= 1
        if blocks:
            active = json.loads(blocks[0].content.split("\n", 1)[1])
            assert active == {"compare-products": self.expected}
            assert all("instructions" not in json.loads(m.content)
                       for m in messages if m.type == "tool" and m.name == "load_skill")
        response = await self.model.reply(messages, tools)
        self.report["calls"].append({
            "kind": "reply", "protected_body_exact": bool(blocks),
            "tool_calls": [call["name"] for call in response.tool_calls],
            "text": response.content, "usage": response.usage_metadata,
            "model": response.response_metadata.get("model"),
            "provider": response.response_metadata.get("provider"),
        })
        return response

    async def summarize(self, messages):
        # 不把完整执行规则作为摘要材料；所有正文来自 active_skills 的原文快照。
        encoded = json.dumps(self.expected, ensure_ascii=False)
        assert all(encoded not in m.content for m in messages)
        response = await self.model.summarize(messages)
        self.report["calls"].append({"kind": "summary", "skill_body_excluded": True,
                                     "usage": response.usage_metadata})
        return response


async def verify(output, report):
    config = replace(Config.load(), data_dir=output.parent / "isolated-data",
                     langfuse_public_key="", langfuse_secret_key="", langfuse_base_url="")
    if not config.chat_configured:
        raise RuntimeError("MODEL_UNCONFIGURED")
    store = Store(config.data_dir / "sessions.sqlite3")
    body = skills_for_role("main")[1][0].invoke({"name": "compare-products"})["instructions"]
    real = ChatModel(config)
    observed = ObservedModel(real, report, body)
    try:
        async with open_conversation(observed, [], [], store, "synthetic-buyer", "skill-smoke", config) as chat:
            async with asyncio.timeout(180):
                state = await chat.run("请使用 compare-products 技能，先加载完整步骤。现在没有具体商品，"
                                       "不要调用搜索专家或查询商品，只按步骤告诉我还需要哪些资料。")
            assert state.values["active_skills"] == {"compare-products": body}
            report["main_activation"] = True

        # 重新打开连接，使用持久化检查点中的正文继续同一个会话。
        start = len(observed.inputs)
        async with open_conversation(observed, [], [], store, "synthetic-buyer", "skill-smoke", config) as chat:
            async with asyncio.timeout(180):
                await chat.run("继续刚才的比较流程。先不要查商品，也不用重新加载，"
                               "只说明遇到资料未提供的规格应该怎么处理。")
            assert any(m.name == "active_skills" for m in observed.inputs[start])
            report["cross_turn_and_reopen"] = True
            # 合成大量旧轮次以触发真实摘要，避免把真实用户聊天写入验证记录。
            history = []
            for i in range(8):
                history.extend([
                    HumanMessage(content=f"测试记录{i}：这里只保留历史，不执行商品操作。", id=f"history-user-{i}"),
                    AIMessage(content="历史资料：" + ("已查看演示信息。" * 150), id=f"history-assistant-{i}"),
                ])
            await chat.graph.aupdate_state(chat.config, {"messages": history}, as_node="model")

        config.input_token_limit = 24000
        start = len(observed.inputs)
        async with open_conversation(observed, [], [], store, "synthetic-buyer", "skill-smoke", config) as chat:
            async with asyncio.timeout(180):
                state = await chat.run("回到刚才的商品比较流程，不查商品，只说明资料不足时应如何处理。")
            assert state.values.get("history_summary")
            assert state.values["active_skills"] == {"compare-products": body}
            assert not any(m.name == "load_skill" for m in state.values["messages"])
            assert any(m.name == "active_skills" for m in observed.inputs[start])
            report["after_real_summary"] = True

        # 同样验证专家从实际工具节点激活正文，避免只测手动构造的状态。
        config.input_token_limit = 45000
        exe = Execution(store, "synthetic-buyer", "expert-smoke", config)
        graph = build_search_agent(observed, [], [], exe)
        async with asyncio.timeout(180):
            result = await graph.ainvoke({
                "messages": [HumanMessage(content="请先加载 compare-products。没有商品资料，"
                                                   "只依据步骤说明缺失规格怎样处理，不要搜索。")],
                "active_skills": {}, "buyer_text": "先说明商品比较的方法。",
                "run_id": "expert-smoke-run", "dispatch_id": "expert-smoke", "steps": 0,
                "turn_clock": "2026-11-15 18:00",
            })
        assert result["active_skills"] == {"compare-products": body}
        assert not result.get("partial")
        report["expert_activation"] = True
        report["passed"] = True
    finally:
        await real.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        raise SystemExit("报告已存在，请使用新文件名保留原始证据。")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"passed": False, "calls": []}
    try:
        asyncio.run(verify(output, report))
    except Exception as error:
        report["error"] = type(error).__name__
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "calls"}, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
