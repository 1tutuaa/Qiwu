"""按买家的用途注册商城工具。

新增工具时在对应的业务模块定义，再由这里显式注册。
用户和会话身份由已鉴权的请求提供，各工厂接收执行工具所需的依赖。
"""
from .catalog import build_catalog_tools
from .evidence import build_evidence_tools
from .knowledge import build_knowledge_tools
from .order_confirmations import build_order_confirmation_tools
from .order_queries import build_order_query_tools
from .preferences import build_preference_tools


def build_tools(gateway, knowledge, store, owner, session, evidence, *, catalog, external_tools=()):
    return [
        # 选商品
        *build_catalog_tools(catalog, store, owner, session),

        # 查资料（商城指南、规则和可选的联网资料）
        *build_knowledge_tools(knowledge, evidence),
        *external_tools,

        # 办订单（查询已有订单，或准备确认卡）
        *build_order_query_tools(gateway),
        *build_order_confirmation_tools(gateway, store, owner, session),

        # 记偏好（跨会话的账号偏好）
        *build_preference_tools(store, owner, session),

        # 翻历史（当前会话的原话和工具结果）
        *build_evidence_tools(store, owner, session),
    ]
