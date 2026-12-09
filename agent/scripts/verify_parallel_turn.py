"""经真实 SSE 入口检查两项任务是否来自同一批次、执行重叠，并分别取得订单卡与商品。"""
import argparse
import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

import httpx
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from app.commerce.config import Config


async def run(output, agent_url="http://127.0.0.1:5174", data_dir=None):
    endpoint = urlsplit(agent_url)
    if (endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
            or endpoint.username or endpoint.password or endpoint.path or endpoint.fragment or endpoint.query):
        raise ValueError("只允许本地测试服务")
    if output.exists():
        raise ValueError("请为本次验收使用新报告路径")
    session = "parallel-turn-" + uuid4().hex
    report = {"session": session, "events": [], "passed": False}
    message = "热水壶买三件，再查一下有没有电饭煲"
    async with httpx.AsyncClient(trust_env=False, timeout=190) as client:
        auth = await client.post("http://127.0.0.1:5174/api/auth/login", json={
            "username": os.environ["SHOP_SMOKE_USERNAME"], "password": os.environ["SHOP_SMOKE_PASSWORD"],
        })
        auth.raise_for_status()
        headers = {"Authorization": "Bearer " + auth.json()["data"]["token"]}
        me = await client.get("http://127.0.0.1:5174/api/shop/me", headers=headers)
        me.raise_for_status()
        owner = me.json()["data"]["userId"]
        # 模拟买家在此前对话已经选定 SKU 并提供地址；本脚本只验证报价，不点击下单。
        setup = await client.post(agent_url + "/shop-agent/chat", headers=headers, json={
            "session_id": session, "message": "请查热水壶 SKU1002 的规格。本次送到联调测试市示例路1号101室。先展示商品就好。"})
        setup.raise_for_status()
        prior = setup.json()
        report["setupTools"] = [s["tool"] for s in prior["steps"]]
        result = None
        try:
            assert any(p["skuId"] == "SKU1002" for m in prior["messages"] for p in m.get("products", []))
            assert not prior["pending_actions"] and not {"trade_agent", "search_agent"}.intersection(report["setupTools"])
            report["buyer"] = message
            start = time.monotonic()
            async with client.stream("POST", agent_url + "/shop-agent/chat/stream", headers=headers,
                                     json={"session_id": session, "message": message}) as stream:
                stream.raise_for_status()
                event = ""
                async for line in stream.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                        if event in {"tool_start", "tool_end", "error"}:
                            report["events"].append({"ms": round((time.monotonic()-start)*1000), "event": event, **data})
                        if event == "done":
                            result = data
            assert result, "未收到完成事件"
            report["runId"] = result["run_id"]
            report["steps"] = result["steps"]
            report["text"] = result["text"]
            # 普通工具与专家均可承担任务；两种目标必须来自同一主模型消息且执行重叠。
            starts = [e for e in report["events"] if e["event"] == "tool_start"]
            ends = {e["id"]: e for e in report["events"] if e["event"] == "tool_end" and e.get("status") == "ok"}
            pairs = [(a, b) for a in starts for b in starts
                     if a["tool"] in {"search_agent", "product_search_tool"}
                     and b["tool"] in {"trade_agent", "prepare_order"}
                     and a["id"].split(":")[0] == b["id"].split(":")[0]
                     and a["id"] in ends and b["id"] in ends]
            assert pairs, "未在同一批获得两项成功结果"
            search, trade = max(pairs, key=lambda pair: min(ends[e["id"]]["ms"] for e in pair) - max(e["ms"] for e in pair))
            starts = {e["tool"]: e for e in (search, trade)}
            report["overlapMs"] = min(ends[e["id"]]["ms"] for e in starts.values()) - max(e["ms"] for e in starts.values())
            assert report["overlapMs"] > 0, "两个任务没有同时运行"
            # 公共 SSE 只广播专家边界。用派发 ID 关联私有检查点，核对专家真正调用的业务工具。
            path = (data_dir or Config.load().data_dir) / "checkpoints.sqlite3"
            children = {}
            applied = []
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("""SELECT type,checkpoint,MAX(checkpoint_id) FROM checkpoints
                    WHERE thread_id=? AND checkpoint_ns<>'' GROUP BY checkpoint_ns""", (f"shop:{owner}:{session}",))
                serializer = JsonPlusSerializer()
                for typ, blob, _ in rows:
                    child = serializer.loads_typed((typ, blob))["channel_values"]
                    if child.get("run_id") == result["run_id"]:
                        good = []
                        for msg in child["messages"]:
                            if msg.type != "tool":
                                continue
                            value = json.loads(msg.content)
                            if "error" not in value:
                                good.append(msg.name)
                            if msg.name == "product_search_tool":
                                applied.append({"actual": value.get("appliedSearch"), "error": value.get("error")})
                        children[child["dispatch_id"]] = good
            report["searches"] = applied
            report["expertTools"] = {role: children.get(e["id"], []) for role, e in starts.items() if role.endswith("_agent")}
            ledger = path.with_name("sessions.sqlite3")
            with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                report["dispatchLog"] = [{"expert": name, "status": status, "elapsedMs": elapsed}
                    for name, status, elapsed in db.execute(
                        "SELECT name,status,elapsed_ms FROM run_events WHERE run_id=? AND kind='dispatch' ORDER BY id",
                        (result["run_id"],))]
            for role, used in report["expertTools"].items():
                assert any(r["expert"] == role and r["status"] == "completed" for r in report["dispatchLog"])
                assert ("prepare_order" if role == "trade_agent" else "product_search_tool") in used
            card, = [c for c in result["pending_actions"] if c["kind"] == "order"]
            report["quoteItems"] = [{"skuId": i["skuId"], "quantity": int(i["quantity"])} for i in card["payload"]["items"]]
            report["returnedProducts"] = [p["skuId"] for p in result["messages"][-1].get("products", [])]
            assert report["quoteItems"] == [{"skuId":"SKU1002", "quantity":3}]
            assert {"SKU1001W", "SKU1001G"}.intersection(report["returnedProducts"])
            report["passed"] = True
        finally:
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS: same dispatch batch, overlapping tasks, verified kettle quote and rice cooker results")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    asyncio.run(run(parser.parse_args().output))
