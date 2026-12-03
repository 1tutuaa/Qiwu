"""真实模型 + SSE + Java 联调：搜索、RAG、确认下单、查询、确认取消。只创建合成待付款订单。"""
import asyncio
import argparse
import json
import time
import uuid
import os
from datetime import datetime
from pathlib import Path
import httpx


async def run(output=None, agent_url="http://127.0.0.1:8011"):
    from urllib.parse import urlsplit
    endpoint = urlsplit(agent_url)
    if (endpoint.scheme != "http" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
            or endpoint.username or endpoint.password or endpoint.path or endpoint.query or endpoint.fragment):
        raise ValueError("演示登录凭证只允许发到本机 Agent 根地址")
    target = Path(output) if output else Path(__file__).resolve().parents[1] / "eval/verification" / f"commerce-live-{datetime.now():%Y%m%d-%H%M%S}.json"
    if target.exists():
        raise SystemExit("报告已存在，请换新文件保留失败与成功的历史证据")
    target.parent.mkdir(parents=True, exist_ok=True)
    records = []

    def record(value):
        records.append(value)
        target.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    async with httpx.AsyncClient(timeout=190) as client:
        auth = (await client.post("http://127.0.0.1:8090/api/auth/login", json={"username": os.environ["SHOP_SMOKE_USERNAME"], "password": os.environ["SHOP_SMOKE_PASSWORD"]})).json()
        assert auth["code"] == "OK", auth
        headers = {"Authorization": "Bearer " + auth["data"]["token"]}
        session = "commerce-smoke-" + uuid.uuid4().hex
        identifier = None

        async def chat(message):
            events = []; started = time.monotonic(); first_token = None; event = None
            async with client.stream("POST", f"{agent_url}/shop-agent/chat/stream", headers=headers,
                                     json={"session_id": session, "message": message}) as response:
                assert response.status_code == 200, await response.aread()
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:]); events.append({"event": event, "data": data})
                        if event == "token" and first_token is None:
                            first_token = round(time.monotonic() - started, 3)
            record({"query": message, "first_token_seconds": first_token, "total_seconds": round(time.monotonic() - started, 3), "events": events})
            assert events and events[-1]["event"] == "done", "流未完成，见独立报告"
            return events[-1]["data"]

        try:
            found = await chat("帮我找20港元以内的切皮三文治方麦包，展示百佳的商品。检索商城规则说明报价会不会占库存，并给出依据。先展示商品，不下单。")
            assert any(m.get("products") for m in found["messages"]), "未展示真实商品卡"
            assert found["sources"], "选购解释缺少 RAG 出处"
            assert any(step["tool"] in {"product_search_tool", "search_agent"} for step in found["steps"]), "未实际检索商品"
            result = await chat("我要百佳的切皮三文治方麦包６片装，SKUHK-P000003983-PARKNSHOP，1份。收货地址：联调测试市测试区示例路1号101室。这些都是合成测试数据，请准备订单确认单。")
            cards = [a for a in result["pending_actions"] if a["kind"] == "order"]
            assert cards, "模型未生成购物确认卡"
            assert any(step["tool"] in {"prepare_order", "trade_agent"} for step in result["steps"]), "未实际准备订单卡"
            card = cards[0]
            decision_url = f"{agent_url}/shop-agent/actions/{card['id']}/decision"
            reply = (await client.post(decision_url, headers=headers, json={"approved": True})).json()
            record({"kind": "confirmed_order", "response": reply})
            assert reply["status"] == "DONE", reply
            identifier = reply["result"]["orderId"]
            assert reply["result"]["status"] == "PENDING_PAYMENT"
            again = (await client.post(decision_url, headers=headers, json={"approved": True})).json()
            assert again["result"]["orderId"] == identifier
            simple = await chat("算了我不想要了，帮我去掉这个订单吧")
            card, = [a for a in simple["pending_actions"] if a["kind"] == "cancel"]
            assert card["payload"]["orderId"] == identifier and "请核对" in simple["text"]
            assert any(s["tool"] == "prepare_cancel" for s in simple["steps"]), "简单取消应直接调用准备工具"
            before = (await client.get(f"http://127.0.0.1:8090/api/shop/orders/{identifier}", headers=headers)).json()["data"]
            assert before["status"] == "PENDING_PAYMENT"
            record({"kind": "cancel_before_click", "order_id": identifier, "status": before["status"]})
            result = await chat(f"查询订单{identifier}并说明未付款取消规则，检索规则后准备取消确认卡。")
            assert result["sources"]
            cancellations = [a for a in result["pending_actions"] if a["kind"] == "cancel"]
            assert cancellations, "模型未生成取消确认卡"
            result = (await client.post(f"{agent_url}/shop-agent/actions/{cancellations[0]['id']}/decision", headers=headers, json={"approved": True})).json()
            record({"kind": "confirmed_cancel", "response": result})
            assert result["status"] == "DONE"
            actual = (await client.get(f"http://127.0.0.1:8090/api/shop/orders/{identifier}", headers=headers)).json()["data"]
            assert actual["status"] == "CANCELLED"
            record({"kind": "result", "passed": True, "order_id": identifier})
            print("PASS: real model shopping search, RAG, SSE, confirmed order, repeat confirmation, query and cancellation")
        finally:
            # 中途失败时也释放本次合成订单的库存，不影响其他订单。
            if identifier:
                await client.post(f"http://127.0.0.1:8090/api/shop/orders/{identifier}/cancel", headers=headers, json={})
            await client.post("http://127.0.0.1:8090/api/auth/logout", headers=headers, json={})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    parser.add_argument("--agent-url", default="http://127.0.0.1:8011")
    args = parser.parse_args()
    asyncio.run(run(args.output, args.agent_url))
