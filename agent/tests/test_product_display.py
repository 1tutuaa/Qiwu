"""验证模型工具消息、实时商品卡与 SQLite 回放使用同一顺序和编号。"""
import asyncio
import json

from langchain_core.messages import AIMessage

from test_commerce import PRODUCT, make_client
from test_expert_workflow import ScriptedModel, call, invoke, assign
from test_sse import frames

AUTH = {"Authorization": "Bearer a"}
SESSION = "product-order-test"


def product(sku, price=1000):
    return {**PRODUCT, "skuId": sku, "title": sku, "priceCents": price}


def identities(products):
    return [(p["displayIndex"], p["skuId"]) for p in products]


def tool_products(messages):
    return [json.loads(m.content)["products"] for m in messages
            if m.type == "tool" and "products" in json.loads(m.content)]


def test_parallel_and_later_batches_share_order_with_model_stream_and_restart(tmp_path):
    model = ScriptedModel([
        invoke(call("product_search_tool", {"query": "slow"}, "first"),
               call("product_search_tool", {"query": "fast"}, "second")),
        invoke(call("product_search_tool", {"query": "more"}, "third")),
        AIMessage(content="推荐商品 2。"),
        invoke(call("product_search_tool", {"query": "new-turn"}, "fourth")),
        AIMessage(content="本轮商品 1。"),
    ])
    client, _, _ = make_client(tmp_path, model)
    slow_started, fast_finished = asyncio.Event(), asyncio.Event()

    async def search(query, *args, **kwargs):
        if query == "slow":
            slow_started.set()
            await asyncio.wait_for(fast_finished.wait(), 3)
            await asyncio.sleep(0.02)
            rows = [product("SKU-A"), product("SKU-B")]
        elif query == "fast":
            await asyncio.wait_for(slow_started.wait(), 3)
            fast_finished.set()
            rows = [product("SKU-B", 1200), product("SKU-C")]
        elif query == "more":
            rows = [product("SKU-D"), product("SKU-A", 1500)]
        else:
            rows = [product("SKU-C")]
        return {"products": rows, "nextCursor": None}

    client.app.state.runtime.catalog.search = search
    response = client.post("/shop-agent/chat/stream", headers=AUTH,
                           json={"session_id": SESSION, "message": "比较几个商品"})
    events = frames(response.text)
    assert events[-1][0] == "done", response.text
    # 后发工具先完成，但卡片仍按 first -> second 排列；同 SKU 不占两个编号。
    ended = [data["id"] for name, data in events if name == "tool_end"]
    assert ended[0].endswith(":second") and ended[1].endswith(":first")
    batches = [data for name, data in events if name == "products"]
    assert [identities(rows) for rows in batches] == [
        [(1, "SKU-A"), (2, "SKU-B"), (3, "SKU-C")],
        [(1, "SKU-A"), (2, "SKU-B"), (3, "SKU-C"), (4, "SKU-D")],
    ]
    assert batches[-1][0]["priceCents"] == 1500
    seen = tool_products(model.seen[2][0])
    assert [identities(rows) for rows in seen] == [
        [(1, "SKU-A"), (2, "SKU-B")], [(2, "SKU-B"), (3, "SKU-C")],
        [(1, "SKU-A"), (4, "SKU-D")],
    ]
    final = events[-1][1]["messages"][-1]["products"]
    assert final == batches[-1]
    restarted, _, _ = make_client(tmp_path)
    restored = restarted.get(f"/shop-agent/sessions/{SESSION}", headers=AUTH).json()
    assert restored["messages"][-1]["products"] == final

    next_result = client.post("/shop-agent/chat", headers=AUTH,
                             json={"session_id": SESSION, "message": "这次只查另一款"}).json()
    assert identities(next_result["messages"][-1]["products"]) == [(1, "SKU-C")]
    assert identities(next_result["messages"][-3]["products"]) == identities(final)


def test_expert_products_are_renumbered_in_parent_and_all_cards_reach_model(tmp_path):
    model = ScriptedModel([
        invoke(call("product_search_tool", {"query": "prefix"}, "direct")),
        invoke(assign("search_agent", "查询其他商品，用 SKU 汇报", "delegate")),
        invoke(call("product_search_tool", {"query": "expert"}, "inside")),
        AIMessage(content="已核对 SKU-E8。"),
        AIMessage(content="商品 10 可供选择。"),
    ])
    client, _, _ = make_client(tmp_path, model)

    async def search(query, *args, **kwargs):
        rows = [product("SKU-A")] if query == "prefix" else [product(f"SKU-E{i}") for i in range(9)]
        return {"products": rows, "nextCursor": None}

    client.app.state.runtime.catalog.search = search
    response = client.post("/shop-agent/chat/stream", headers=AUTH,
                           json={"session_id": SESSION, "message": "先查一款，再请专家查其他款"})
    events = frames(response.text)
    assert events[-1][0] == "done", response.text
    batches = [data for name, data in events if name == "products"]
    # 专家内部没有向页面偷发局部编号；父图才把它们接在商品 1 后面。
    assert len(batches) == 2
    expected = [(1, "SKU-A")] + [(i + 2, f"SKU-E{i}") for i in range(9)]
    assert identities(batches[-1]) == expected
    parent_result = tool_products(model.seen[-1][0])[-1]
    assert identities(parent_result) == expected[1:]
    assert len(parent_result) == 9  # 不能只给模型前八张，却给页面九张。
    assert identities(events[-1][1]["messages"][-1]["products"]) == expected


def test_interrupted_batch_resumes_with_same_order_without_repeating_finished_search(tmp_path):
    model = ScriptedModel([
        invoke(call("product_search_tool", {"query": "first"}, "first"),
               call("product_search_tool", {"query": "retry"}, "second")),
    ])
    client, _, _ = make_client(tmp_path, model)
    counts = {"first": 0, "retry": 0}
    first_finished = asyncio.Event()

    async def search(query, *args, **kwargs):
        counts[query] += 1
        if query == "first":
            first_finished.set()
            return {"products": [product("SKU-A")], "nextCursor": None}
        if counts[query] == 1:
            await asyncio.wait_for(first_finished.wait(), 3)
            await asyncio.sleep(0.05)
            raise RuntimeError("模拟第二支查询中断")
        return {"products": [product("SKU-B")], "nextCursor": None}

    client.app.state.runtime.catalog.search = search
    first = client.post("/shop-agent/chat/stream", headers=AUTH,
                        json={"session_id": SESSION, "message": "同时查两款"})
    assert any(name == "error" for name, _ in frames(first.text))
    assert not any(name == "products" for name, _ in frames(first.text))
    restarted, _, _ = make_client(tmp_path, ScriptedModel([AIMessage(content="商品 1 和商品 2 已返回。")]))
    restarted.app.state.runtime.catalog.search = search
    response = restarted.post(f"/shop-agent/sessions/{SESSION}/resume/stream", headers=AUTH, json={})
    events = frames(response.text)
    assert events[-1][0] == "done", response.text
    assert counts == {"first": 1, "retry": 2}
    expected = [(1, "SKU-A"), (2, "SKU-B")]
    assert identities(next(data for name, data in events if name == "products")) == expected
    assert identities(events[-1][1]["messages"][-1]["products"]) == expected
