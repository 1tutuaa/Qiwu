"""预算治理采用预留后结算语义；未知成本保守记账，中断恢复不重置累计预算。"""
import json
from langchain_core.messages import convert_to_openai_messages
from langchain_core.utils.function_calling import convert_to_openai_tool

def estimate_input(messages, tools):
    """没有模型专用 tokenizer 时，用 UTF-8 字节上界加协议余量估算，包括工具 schema。"""
    payload = [convert_to_openai_messages(messages), [convert_to_openai_tool(t) for t in tools]]
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 512
