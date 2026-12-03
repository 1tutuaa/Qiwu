"""单次工具调用标识；用于检查点重放时复用同一确认卡。"""
from contextvars import ContextVar

# 同一 AIMessage.id 与 call.id 在恢复时保持不变；不能只用供应商的 call.id。
# ContextVar 在并发会话间隔离，由图工具节点 set/reset，工具只读取。
TOOL_CALL_ID = ContextVar("shop_tool_call_id", default=None)
