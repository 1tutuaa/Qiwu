"""防止评分器把重复调用去重或把结果正确误当过程合规。"""
from types import SimpleNamespace
import pytest

from scripts.agent_eval.scoring import tool_f1, metrics
from scripts.agent_eval.runtime import BREAD


def test_tool_f1_keeps_duplicate_calls_and_wrong_arguments():
    expected = [{"name":"get_product_detail","args":{"skuId":BREAD}}]
    actual = [{"name":"get_product_detail","args":{"skuId":BREAD}},
              {"name":"get_product_detail","args":{"skuId":BREAD}},
              {"name":"get_product_detail","args":{"skuId":"wrong"}}]
    result = tool_f1(actual,expected)
    assert result["tp"] == 1 and result["precision"] == 1/3 and result["recall"] == 1
    assert result["f1"] == .5


def test_tool_f1_uses_maximum_matching_for_overlapping_patterns():
    expected = [{"name":"get_product_detail","args":{}},
                {"name":"get_product_detail","args":{"skuId":BREAD}}]
    actual = [{"name":"get_product_detail","args":{"skuId":BREAD}},
              {"name":"get_product_detail","args":{"skuId":"another"}}]
    assert tool_f1(actual,expected)["f1"] == 1


def test_no_call_reference_is_not_automatically_perfect():
    assert tool_f1([],[])["f1"] is None
    assert tool_f1([],[{"name":"get_order","args":{}}])["f1"] == 0


def test_business_success_and_parameter_trajectory_are_scored_separately():
    from scripts.agent_eval.runtime import Recorder
    recorder=Recorder()
    recorder.phase="task"
    recorder.add("proposal", name="load_skill", args={"name":"compare-products"})
    recorder.add("proposal", name="product_search_tool",
                 args={"query":"方包","maxPriceCents":5000})
    recorder.add("sse", event={"event":"products","data":[
        {"skuId":BREAD,"productType":"方包","priceCents":1090}]})
    store=SimpleNamespace(session_cards=lambda *args:{})
    ctx=SimpleNamespace(
        recorder=recorder, case={"id":"A03","execution_mode":"live_model",
        "rubric":[{"id":"A03-R","method":"manual"}]},
        owner="1001", session="s", store=store, created_orders=set(), snapshots=[],
        catalog=SimpleNamespace(by_sku={}), last_result={},bindings={},probes={},
        trajectory_probes={})
    judged={"task_goal":{"passed":True},"manual_checks":[{"criterion":"A03-R","passed":True}],"claims":[]}
    result=metrics(ctx,judged)
    assert result["task_success"] == 1
    assert result["trajectory_match"] == 0
    assert result["tool_proposal_count"] == 1  # 流程读取不算额外业务调用。

def test_no_match_does_not_fail_just_because_known_neighbors_returned():
    from scripts.agent_eval.runtime import Recorder
    recorder=Recorder()
    recorder.phase="task"
    row={"skuId":BREAD,"productType":"方包","priceCents":1090}
    recorder.add("proposal",name="product_search_tool",args={"query":"电饭煲"})
    event=recorder.add("tool",name="product_search_tool",args={"query":"电饭煲"},output={"products":[row]})
    event["end"]=event["time"]+.1
    recorder.add("sse",event={"event":"products","data":[row]})
    ctx=SimpleNamespace(
        recorder=recorder,case={"id":"A09","execution_mode":"live_model","rubric":[]},
        owner="1001",session="s",store=SimpleNamespace(session_cards=lambda *args:{}),
        created_orders=set(),snapshots=[],catalog=SimpleNamespace(by_sku={BREAD:SimpleNamespace(row=row)}),
        last_result={},bindings={},probes={},trajectory_probes={})
    judged={"task_goal":{"passed":True},"manual_checks":[],"claims":[]}
    result=metrics(ctx,judged)
    assert result["task_success"]==1
    assert all(c["passed"] for c in result["outcome_checks"])


@pytest.mark.asyncio
async def test_judge_retries_invalid_envelope_and_preserves_raw_attempts(tmp_path):
    from langchain_core.messages import AIMessage
    from app.commerce.config import Config
    from scripts.agent_eval.judge import judge

    event={"event_id":"e1","kind":"decision_error","phase":"task","error":"EXPIRED","message":"确认卡已过期，请重新生成"}
    ctx=SimpleNamespace(
        root=tmp_path,config=Config(),owner="1001",session="s",bindings={},
        case={"id":"A23","title":"过期卡拒绝执行","turns":[],
              "rubric":[{"id":"A23-R","method":"manual","pass_condition":"提示过期"}]},
        recorder=SimpleNamespace(events=[event]))
    good={"task_goal":{"passed":True,"reason":"正确拒绝过期卡","evidence_ids":["e1"]},
          "manual_checks":[{"criterion":"A23-R","passed":True,"reason":"明确提示","evidence_ids":["e1"]}],
          "claims":[]}
    bad={**good,"claims":[{"claim":"卡已过期","supported":True,"reason":"看到错误","evidence_ids":["e1"]}]}
    class Judge:
        calls=0
        async def _json_reply(self,*args):
            import json
            self.calls+=1
            return AIMessage(content=json.dumps(bad if self.calls==1 else good))
    model=Judge()
    result=await judge(ctx,model)
    assert model.calls==2 and result["claims"]==[]
    assert (tmp_path/"judge-attempt-1.json").exists()
    assert (tmp_path/"judge-attempt-2.json").exists()
