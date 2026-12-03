"""图节点依赖容器；数据库连接和凭据不进入 checkpoint。"""
from contextvars import ContextVar
from ..persistence.runs import RunLedger
from ..persistence.evidence import ToolEvidence

TRACE_ID: ContextVar[str | None] = ContextVar("commerce_trace", default=None)

class Execution:
    def __init__(self, store, owner, session, config):
        self.store = store
        self.owner, self.session, self.config = owner, session, config
        self.ledger, self.evidence = RunLedger(store), ToolEvidence(store)
