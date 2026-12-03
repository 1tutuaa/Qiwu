"""从真实对话入口验证模型填写的规格与会话查询证据。"""
from langchain_core.messages import AIMessage
from test_commerce import DRAFT, make_client
from test_expert_workflow import ScriptedModel, call, invoke, assign, AUTH, SESSION


def test_quote_uses_returned_variant_and_model_draft(tmp_path):
    sku = DRAFT["items"][0]["skuId"]  # 奶油白规格
    model = ScriptedModel([
        invoke(call("get_product_detail", {"skuId": sku}, "detail")),
        AIMessage(content="已查到规格。"),
        invoke(assign("trade_agent", "按选定规格准备报价", "trade")),
        invoke(call("prepare_order", {"draft": DRAFT}, "quote")),
        AIMessage(content="已报价"), AIMessage(content="请核对确认卡。"),
    ])
    client, store, _ = make_client(tmp_path, model)
    for text in ("帮我找绿色电饭煲，预算20元。", "寄测试收货地址一号楼，一台，请出报价。"):
        response = client.post("/shop-agent/chat", headers=AUTH, json={"session_id": SESSION, "message": text})
        assert response.status_code == 200, response.text
    card, = store.pending(SESSION, "1001")
    assert card["payload"]["items"][0]["skuId"] == sku
    assert card["payload"]["items"][0]["specification"] == "白色"
    assert int(card["payload"]["totalCents"]) > 2000
