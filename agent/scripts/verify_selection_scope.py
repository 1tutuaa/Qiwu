"""同一会话从毛巾转到水壶，用真实模型、商品索引和 Java 报价检查两个选购范围。"""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from app.commerce.bootstrap import create_app
from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config
from app.commerce.integrations.java import JavaGateway
from app.commerce.models.chat import ChatModel


async def run(output):
    # 每次运行保存独立证据，即使中途失败也可检查最后一轮实际参数。
    output.parent.mkdir(parents=True, exist_ok=True)
    output.touch(exist_ok=False)
    report = {"turns": [], "passed": False}
    config = Config.load()
    assert config.java_url.rstrip("/") in {"http://127.0.0.1:8080", "http://127.0.0.1:18080"}, "仅在本机演示 Java 上运行"

    class Model(ChatModel):
        async def reply(self, messages, tools):
            result = await super().reply(messages, tools)
            for call in result.tool_calls:
                if call["name"] == "product_search_tool":
                    turn["search_calls"].append(call["args"])
            return result

    class Catalog(ProductSearch):
        async def search(self, query, category, filters, after="", product_type="", *, preferences=""):
            result = await super().search(query, category, filters, after, product_type, preferences=preferences)
            turn["searches"].append({"query": query, "product_type": product_type, "filters": filters,
                                     "skus": [p["skuId"] for p in result["products"]], "mode": result["retrieval_mode"]})
            return result

    class Gateway(JavaGateway):
        async def quote(self, draft):
            quote = await super().quote(draft)
            turn["quotes"].append({"request_items": draft["items"], "returned_items": quote["items"],
                                   "total_cents": quote["totalCents"]})
            return quote

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    with TemporaryDirectory() as tmp:
        config.local_embedding_dir = config.local_embedding_dir or config.data_dir / "models" / "bge-small-zh-v1.5"
        config.data_dir = Path(tmp)
        app = create_app(config, Model(config), catalog=Catalog(config),
                         gateway_factory=lambda token: Gateway(config.java_url, token))
        async with httpx.AsyncClient() as java:
            login = await java.post(config.java_url + "/api/auth/login", json={"userId": 1001})
            headers = {"Authorization": "Bearer " + login.json()["data"]["token"]}
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://scope-test", headers=headers,
        ) as client:
            async def chat(message):
                nonlocal turn
                turn = {"message": message, "search_calls": [], "searches": [], "quotes": []}
                report["turns"].append(turn)
                try:
                    response = await client.post("/shop-agent/chat", json={"session_id": session, "message": message})
                    response.raise_for_status()
                    result = response.json()
                    turn["steps"] = [s["tool"] for s in result["steps"]]
                    turn["cards"] = [{"items": c["payload"]["items"], "total_cents": c["payload"]["totalCents"]}
                                     for c in result["pending_actions"] if c["kind"] == "order"]
                    turn["reply"] = result["text"]
                finally:
                    save()
                return turn

            turn = {}
            for carry in (False, True):
                session = "selection-smoke-" + uuid4().hex
                # 默认切换时，水壶单价高于旧上限；另一条路径沿用足够支付一台的预算。
                budget = 150 if carry else 80
                towel = await chat(f"帮我推荐毛巾，预算{budget}元，只要纯棉，不要塑料，先展示商品。")
                assert any("SKU1006" in s["skus"] and s["filters"]["material"] == "纯棉" and
                           "塑料" in s["filters"]["excludedMaterials"] and
                           s["filters"]["maxPriceCents"] == budget * 100 for s in towel["searches"]), towel
                query = "帮我看看水壶，预算沿用刚才的，推荐一款。" if carry else "帮我看看水壶，推荐一款。"
                kettle = await chat(query)
                expected = {"maxPriceCents": 15000 if carry else None, "material": "",
                            "excludedMaterials": [], "minCapacityMl": None}
                assert kettle["search_calls"] and kettle["searches"], kettle
                args_text = json.dumps(kettle["search_calls"], ensure_ascii=False)
                assert all(word not in args_text for word in ("毛巾", "纯棉", "塑料")), kettle
                assert all(s["filters"] == expected for s in kettle["searches"]), kettle
                assert any("SKU1002" in s["skus"] for s in kettle["searches"]), kettle
                order = await chat("要刚推荐的水壶，一台，收货地址是联调测试市示例路1号101室，请准备报价确认单。")
                items = [{"skuId": "SKU1002", "quantity": 1}]
                assert order["quotes"] and all(q["request_items"] == items and int(q["total_cents"]) == 12900
                                               for q in order["quotes"]), order
                assert any(int(c["total_cents"]) == 12900 and [i["skuId"] for i in c["items"]] == ["SKU1002"]
                           for c in order["cards"]), order
    report["passed"] = True
    save()
    print("PASS: two towel-to-kettle conversations, search filters, Java quotes and confirmation cards")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    asyncio.run(run(parser.parse_args().output))
