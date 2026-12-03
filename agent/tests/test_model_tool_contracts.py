"""检查普通响应与 SSE 共用的模型工具 schema，包括订单草稿中的嵌套字段。"""
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.commerce.agents.roles import build_expert_tools
from app.commerce.persistence.store import Store
from app.commerce.tools.registry import build_tools


def assert_field_descriptions(schema, path):
    for name, field in schema.get("properties", {}).items():
        location = f"{path}.{name}"
        assert field.get("description", "").strip(), f"缺少模型可见的字段说明：{location}"
        assert_field_descriptions(field, location)
    if "items" in schema:
        assert_field_descriptions(schema["items"], f"{path}[]")
    for branch in schema.get("anyOf", []):
        assert_field_descriptions(branch, path)


def test_registered_tools_explain_each_input_to_the_model(tmp_path):
    store = Store(tmp_path / "session.db")
    tools = build_tools(None, None, store, "buyer", "session", [], catalog=None)
    for tool in [*tools, *build_expert_tools(None, None)]:
        function = convert_to_openai_tool(tool)["function"]
        assert_field_descriptions(function["parameters"], function["name"])
        if function["name"] in {"ask_search_agent", "ask_trade_agent"}:
            assert set(function["parameters"]["properties"]) == {"demands"}
