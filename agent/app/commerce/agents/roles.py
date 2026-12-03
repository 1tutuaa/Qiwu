"""主导购可直接调用的两个专家工具。模型只填写任务说明，身份和运行信息由程序传递。"""
from typing import Annotated

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .results import collect_result
from ..tools.context import TOOL_CALL_ID


EXPERT_ROLES = {"ask_search_agent": "search_agent", "ask_trade_agent": "trade_agent"}


class ExpertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    demands: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1800)] = Field(
        description="专家可独立执行的任务。引用相关买家原话、已知事实和要求。"
    )


def build_expert_tools(search_graph, trade_graph, execution=None):
    async def consult(graph, role, demands, config):
        # 每份委派有自己的消息历史。两个专家与主导购共用本轮预算和时限。
        call_id = TOOL_CALL_ID.get()
        turn = config["configurable"]["expert_turn"]
        child_input = {
            "messages": [HumanMessage(content=demands, name="expert_task", id=call_id)],
            "active_skills": {},
            # 区分主导购的转述和真实买家消息；两者一起进入子图检查点。
            "buyer_text": turn["buyer_text"], "cart": turn.get("cart"),
            "run_id": turn["run_id"],
            "turn_clock": turn["turn_clock"],
            "dispatch_id": call_id,
            "steps": 0, "observations": [], "stalled": False,
        }
        child_state = await graph.ainvoke(child_input, config=config)
        return collect_result(role, child_state, execution)

    @tool(args_schema=ExpertRequest)
    async def ask_search_agent(demands: str, config: RunnableConfig) -> dict:
        """请搜索专家比较商品、查选购依据，或独立完成需要多轮检索的选购任务。"""
        return await consult(search_graph, "search_agent", demands, config)

    @tool(args_schema=ExpertRequest)
    async def ask_trade_agent(demands: str, config: RunnableConfig) -> dict:
        """请交易专家核对订单、准备购买或取消确认卡。提供已选 SKU 或订单信息。"""
        return await consult(trade_graph, "trade_agent", demands, config)

    return [ask_search_agent, ask_trade_agent]
