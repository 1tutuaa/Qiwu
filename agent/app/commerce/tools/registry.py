"""工具注册入口：显式列表即模型可调用的白名单。

扩展工具时先在对应业务文件定义，再在这里注册。只向工厂传入所需依赖；
工具不直接读取全局应用，不从模型参数中获取用户身份。
"""
from .catalog import build_catalog_tools
from .orders import build_order_tools
from .knowledge import build_knowledge_tools
from .actions import build_action_tools
from .evidence import build_evidence_tools
from .preferences import build_preference_tools


def build_tools(gateway, knowledge, store, owner, session, evidence, *, catalog, external_tools=()):
    return [
        *external_tools,
        #3.1商品查询工具
        *build_catalog_tools(catalog, store, owner, session),
        # 3.2订单查询工具
        *build_order_tools(gateway),
        # 3.3 商城知识检索工具
        *build_knowledge_tools(knowledge, evidence),
        # 3.4 订单确认卡工具
        *build_action_tools(gateway, store, owner, session),
        # 3.5 工具结果回查工具
        *build_evidence_tools(store, owner, session),
        *build_preference_tools(store, owner, session),
    ]
