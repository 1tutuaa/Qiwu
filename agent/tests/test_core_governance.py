"""六项补强的边界回归：真实 SQLite checkpoint/账本，外部依赖使用可控夹具。"""
import asyncio
import json
from app.commerce.config import Config, ROOT

TEST_CATALOG = ROOT / "tests/fixtures/legacy-shop/products.json"
import httpx
import pytest
from langchain_core.messages import HumanMessage, AIMessage, ToolMessage
from app.commerce.governance.admission import Admission
from app.commerce.governance.loop import observe
from app.commerce.persistence.evidence import ToolEvidence, project
from app.commerce.persistence.runs import RunLedger
from app.commerce.persistence.store import Store
from app.commerce.integrations.java import JavaGateway
from app.commerce.tools.catalog import build_catalog_tools
from app.commerce.errors import BusinessError
from test_commerce import make_client, FakeModel, PRODUCT, QUOTE


def test_full_evidence_is_scoped_and_projection_keeps_reference(tmp_path):
    store=Store(tmp_path/"store.db"); evidence=ToolEvidence(store)
    value={"huge":"证据"*10000}; ref=evidence.save("1001","s1",value)
    assert project(value,ref)["evidence_ref"]==ref
    parts=[]; offset=0
    while True:
        page=evidence.read("1001","s1",ref,offset);parts.append(page["content"])
        if page["next_offset"] is None: break
        offset=page["next_offset"]
    assert json.loads("".join(parts))==value
    for owner,session in (("2001","s1"),("1001","s2")):
        with pytest.raises(BusinessError): evidence.read(owner,session,ref)


@pytest.mark.asyncio
async def test_python_catalog_filters_full_pool_before_ranking_and_exact_lookup(tmp_path):
    from app.commerce.catalog.search import ProductSearch
    catalog = ProductSearch(Config(product_catalog=TEST_CATALOG))
    tools = {t.name: t for t in build_catalog_tools(catalog, Store(tmp_path/"store.db"), "1001", "session")}
    try:
        found = await tools["product_search_tool"].ainvoke({"query":"水壶","maxPriceCents":99900})
        assert found["filters"]["maxPriceCents"] == 99900
        assert found["filters"]["excludedMaterials"] == []
        assert [p["skuId"] for p in found["products"]] == ["SKU1002"]
        assert found["products"][0]["available"] is None
        details = await tools["get_product_detail"].ainvoke({"skuId":"SKU1001W"})
        assert [p["skuId"] for p in details["products"]] == ["SKU1001W"]
    finally:
        await catalog.close()


@pytest.mark.asyncio
async def test_exact_sku_missing_never_becomes_similar_product(tmp_path):
    from app.commerce.catalog.search import ProductSearch
    catalog = ProductSearch(Config(product_catalog=TEST_CATALOG))
    tool = build_catalog_tools(catalog, Store(tmp_path/"s.db"), "1", "s")[1]
    with pytest.raises(BusinessError) as failure:
        await tool.ainvoke({"skuId":"SKU404"})
    assert failure.value.code == "PRODUCT_UNAVAILABLE"
    await catalog.close()


def test_token_reservation_survives_restart_unknown_is_charged_and_usage_settles(tmp_path):
    store=Store(tmp_path/"s.db");ledger=RunLedger(store)
    first=ledger.reserve("run","1","s",1000,2000)
    ledger.settle(first,None,20)
    restarted=RunLedger(Store(tmp_path/"s.db"))
    with pytest.raises(BusinessError): restarted.reserve("run","1","s",1001,2000)
    second=restarted.reserve("run","1","s",800,2000)
    restarted.settle(second,{"input_tokens":100,"output_tokens":20,"total_tokens":120},10)
    assert restarted.summary("run","1","s")=={"charged_tokens":1120,"model_calls":2,"estimated_calls":1}
    assert restarted.summary("run","other","s") is None


def test_loop_detector_tracks_progress_and_changed_results():
    history=[]
    for i in range(3): history,stopped=observe(history,"search",{"query":"水壶"},{"stock":2})
    assert stopped
    _,stopped=observe(history,"search",{"query":"水壶"},{"stock":1});assert not stopped
    _,stopped=observe(history,"search",{"query":"水壶","after":"SKU2"},{"stock":2});assert not stopped


@pytest.mark.asyncio
async def test_admission_bounds_queue_and_releases_lock_on_timeout_and_cancel():
    slots=asyncio.Semaphore(0);admission=Admission(slots,1,0.05);lock=asyncio.Lock()
    async def wait():
        async with admission.enter(lock): raise AssertionError("不能进入")
    task=asyncio.create_task(wait());await asyncio.sleep(0.01)
    with pytest.raises(BusinessError) as error:
        async with admission.enter(asyncio.Lock()): pass
    assert error.value.code=="AGENT_BUSY"
    with pytest.raises(BusinessError) as error: await task
    assert error.value.code=="QUEUE_TIMEOUT" and not lock.locked() and admission.waiting==0
    task=asyncio.create_task(wait());await asyncio.sleep(0.01);task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert not lock.locked() and admission.waiting==0 and slots._value==0


def test_limited_confirmation_keeps_original_key_and_can_retry(tmp_path):
    client,store,gateways=make_client(tmp_path)
    action=store.prepare("1001","session-test","order",QUOTE);gateway=gateways["Bearer a"]
    original=gateway.place
    async def limited(*args): raise BusinessError("RATE_LIMITED","稍后重试")
    gateway.place=limited
    url=f"/shop-agent/actions/{action['id']}/decision";auth={"Authorization":"Bearer a"}
    assert client.post(url,headers=auth,json={"approved":True}).json()["code"]=="RATE_LIMITED"
    assert store.get(action["id"],"1001")["status"]=="RETRY"
    gateway.place=original
    assert client.post(url,headers=auth,json={"approved":True}).json()["status"]=="DONE"
    assert gateway.calls==[QUOTE["quoteId"]]


@pytest.mark.asyncio
async def test_read_receipt_recovers_lost_write_without_second_post():
    posts=[];saved=None
    def handler(request):
        nonlocal saved
        if request.method=="GET": return httpx.Response(200,json={"code":"OK","data":saved})
        posts.append(request.content);saved={"orderId":"123","status":"PENDING_PAYMENT"}
        raise httpx.ReadError("reply lost",request=request)
    gateway=JavaGateway("http://test","Bearer test",httpx.MockTransport(handler))
    with pytest.raises(BusinessError) as error: await gateway.place(QUOTE)
    assert error.value.code=="RESULT_UNKNOWN"
    assert (await gateway.place(QUOTE))["orderId"]=="123" and len(posts)==1
    await gateway.close()


def test_graph_stops_no_progress_and_keeps_product_evidence(tmp_path):
    calls=[AIMessage(content="",tool_calls=[{"name":"product_search_tool","args":{"query":"电饭煲"},"id":f"c{i}","type":"tool_call"}]) for i in range(3)]
    client,_,_=make_client(tmp_path,FakeModel(calls))
    result=client.post("/shop-agent/chat",headers={"Authorization":"Bearer a"},json={"session_id":"session-test","message":"找电饭煲"})
    assert result.status_code==200,result.text
    assert "停止" in result.json()["text"] and result.json()["messages"][-1]["products"]
    assert result.json()["usage"]["model_calls"]==3  # 三次模型调用。
