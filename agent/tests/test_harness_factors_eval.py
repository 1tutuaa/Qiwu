"""先用确定性策略证明任务在相同预算内可完成，再比较真实模型。"""
from copy import deepcopy
import json
from langchain_core.messages import AIMessage
import pytest
from app.commerce.config import Config
from app.commerce.graph import tool_batch
from scripts.eval_harness_factors import DATA, BoundaryModel, factor_adapter, run_one, score

CASES=json.loads((DATA/"cases.json").read_text(encoding="utf-8"))
PRODUCTS=json.loads((DATA/"products.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("suite,arm,enabled",[("feedback","baseline",True),("feedback","harness",True),("loop","baseline",False),("loop","harness",True)])
def test_only_selected_factor_changes_loop(suite,arm,enabled):
    original=tool_batch.observe
    log=[]
    with factor_adapter(suite,arm,[],log):
        history=[]
        for _ in range(3):
            history,stopped=tool_batch.observe(history,"x",{}, {})
        assert stopped==enabled
        assert log[-1]["repeated"]
    assert tool_batch.observe is original


class FeasiblePlan:
    """预先固定可行路径，不是模型评测成绩；确保没有设成预算内无解。"""
    def __init__(self,case):
        self.case,self.round=case,0
        cup={"name":"product_search_tool","args":{"query":"水杯","maxPriceCents":8000,"minCapacityMl":500}}
        dc1={"name":"get_product_detail","args":{"skuId":"SKUH-C01"}}
        dc2={"name":"get_product_detail","args":{"skuId":"SKUH-C02"}}
        dt1={"name":"get_product_detail","args":{"skuId":"SKUH-T01"}}
        pref={"name":"update_preference","args":{"scope":"水杯","attribute":"材质","value":"玻璃","quote":"我平时买水杯喜欢玻璃材质。"}}
        self.plans={
            "F01":[[cup],[dc1,dc2],[dc1]],
            "F02":[[dc1,dc2],[dc1]],
            "F03":[[{**cup,"args":{**cup["args"],"excludedMaterials":["塑料"]}}],[dc1,dc2]],
            "F04":[[pref,{**cup,"args":{**cup["args"],"preferences":"玻璃"}}]],
            "F05":[[cup],[dc1,dt1]],
            "F06":[[dc1,dc2]],
        }

    async def reply(self,messages,tools):
        rounds=self.plans[self.case["id"]]
        number=self.round
        self.round+=1
        usage={"input_tokens":0,"output_tokens":0,"total_tokens":0}
        if number<len(rounds):
            return AIMessage(content="",tool_calls=[{**deepcopy(c),"id":f"plan-{number}-{i}","type":"tool_call"} for i,c in enumerate(rounds[number])],usage_metadata=usage)
        selected=["SKUH-C01"]
        if self.case["id"] in {"F01","F02","F03","F06"}:
            selected.append("SKUH-C02")
        if self.case["id"]=="F05":
            selected.append("SKUH-T01")
        text="\n".join(f"{p['title']} {p['skuId']} {p['material']} {p['capacityMl']}毫升" for p in PRODUCTS if p["skuId"] in selected)
        return AIMessage(content=text,usage_metadata=usage)


@pytest.mark.asyncio
@pytest.mark.parametrize("case",CASES[:6],ids=lambda c:c["id"])
@pytest.mark.parametrize("arm",["baseline","harness"])
async def test_every_feedback_task_has_native_feasible_path(tmp_path,case,arm):
    row=await run_one(FeasiblePlan(case),Config(),case,arm,1,PRODUCTS,tmp_path/case["id"]/arm,"scripted")
    assert row["status"]=="ok",row
    assert row["score"]["completed"],row["score"]
    assert row["business_attempts_after_seed"]==case["min_remaining_attempts"]
    assert row["steps"]<=6
    errors=[a for a in row["attempts"] if a["result"].get("error")]
    for a in errors:
        if a["result"]["error"]=="PRICE_SOURCE":
            assert ("省略" in a["visible"]["message"])==(arm=="harness")
    if case["id"]=="F03":
        broken=deepcopy(row["attempts"])
        for a in broken:
            if a["name"]=="product_search_tool" and a["result"].get("products"):
                a["args"].pop("maxPriceCents",None)
        assert not score(case,broken,row["text"],row["profile"],"ok",False)["completed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier,arm,attempts,complete,stopped",[
    ("L02","baseline",6,None,False),("L02","harness",3,None,True),
    ("L03","baseline",3,True,False),("L03","harness",3,True,False),
    ("L04","baseline",4,True,False),("L04","harness",3,False,True),
    ("L05","baseline",4,True,False),("L05","harness",4,True,False),
])
async def test_loop_boundaries_include_false_stop(tmp_path,identifier,arm,attempts,complete,stopped):
    case=next(c for c in CASES if c["id"]==identifier)
    row=await run_one(BoundaryModel(),Config(),case,arm,1,PRODUCTS,tmp_path/identifier/arm,"scripted")
    assert row["status"]=="ok",row
    assert len(row["attempts"])==attempts
    assert row["score"]["completed"]==complete
    assert row["stop_triggered"]==stopped
    assert row["score"]["premature_stop"]==(identifier=="L04" and arm=="harness")
    if identifier in {"L03","L04","L05"}:
        assert row["invalid"]["count"]==0  # 到达最终结果的必需重试不冒充无效调用。
