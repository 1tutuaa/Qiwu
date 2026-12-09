# Skill、MCP 与导购模块整理

## 代码入口

按修改目的找到负责的模块。完整目录见[工程分层](../../../README.md#分层)。

| 想改什么 | 从哪里开始 |
| --- | --- |
| Skill 的步骤或适用角色 | 编辑 [skills 下的流程文件](../../../skills)。角色目录、文件发现与 `load_skill` 在 [skills/catalog.py](../../../app/commerce/skills/catalog.py)，正文和回执在 [skills/activation.py](../../../app/commerce/skills/activation.py)。主图与专家各自在自己的图状态中保存激活记录。 |
| 联网工具的参数或接入 | [tools/web_search.py](../../../app/commerce/tools/web_search.py) 定义给模型的搜索与提取工具。[integrations/tavily.py](../../../app/commerce/integrations/tavily.py) 校验远端定义、整理来源和用于判重的网页正文。[integrations/mcp.py](../../../app/commerce/integrations/mcp.py) 负责协议会话、发现与调用。 |
| 模型每次读到什么 | [context/model_input.py](../../../app/commerce/context/model_input.py) 组装角色提示、已激活 Skill、历史和本轮参考数据。 |
| 会话如何执行、恢复、补回执 | [services/conversation.py](../../../app/commerce/services/conversation.py) 负责图执行。[persistence/checkpoints.py](../../../app/commerce/persistence/checkpoints.py) 提供 SQLite 连接、线程标识和检查点读取。[session_list.py](../../../app/commerce/services/session_list.py) 决定窗口标题与排序。 |
| 商品卡的前后顺序 | [catalog/display.py](../../../app/commerce/catalog/display.py) 合并同轮 SKU 并把展示编号写回工具消息。[graph/tool_batch.py](../../../app/commerce/graph/tool_batch.py) 按模型请求顺序汇合，每批向页面发布一次商品。 |
| 购物袋与报价中的 SKU、件数 | 共用 [order_types.py](../../../app/commerce/order_types.py) 的 `OrderItem`。 |
| 商品与知识的向量召回 | [infrastructure/retrieval](../../../app/infrastructure/retrieval) 共用编码、Qdrant 同步与查询。[商品过滤](../../../app/commerce/catalog/filters.py) 和[规则过滤](../../../app/commerce/rag/index.py) 各自构造查询条件。 |

LangGraph 按线程保存图检查点，MCP 客户端通过协议发现并调用服务端工具。这两处职责分别对应上述的会话持久化与协议客户端。[LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) · [MCP 架构](https://modelcontextprotocol.io/docs/learn/architecture)

## 验证

- 改动前、最终各通过 249 项测试。中间一次更改移走了评测脚本挂接的 `observe` 入口，29 项回归报错。恢复这个调用入口后全量通过。[基线](../../../eval/verification/module-boundaries-20261208-25lj5q/pytest-before.txt) · [中间失败](../../../eval/verification/module-boundaries-20261208-25lj5q/pytest-final.txt) · [最终测试](../../../eval/verification/module-boundaries-20261208-25lj5q/pytest-release.txt)
- 比较主导购、搜索专家、交易专家的完整工具定义、顺序和 Skill 目录。开启联网时各角色分别看到 17、8、10 项，前后相同。重构前在 `load_skill` 和查单均已执行、尚未汇合时暂停，重构后通过会话列表和 SSE 恢复，按原序读到两项结果与完整 Skill 正文，查单重复执行次数为 0。[旧合同](../../../eval/verification/module-boundaries-20261208-25lj5q/contracts-before.json) · [新合同](../../../eval/verification/module-boundaries-20261208-25lj5q/checkpoint-release/contracts-after.json) · [旧会话恢复](../../../eval/verification/module-boundaries-20261208-25lj5q/checkpoint-release/result.txt)
- 冻结商品用例 19/19、规则用例 10/10 通过。对照新旧实现，六组检索的传入过滤条件与候选上限一致，两个命名空间、本地目录和编码标识也一致。[检索用例](../../../eval/verification/module-boundaries-20261208-25lj5q/commerce-release/report.json) · [Qdrant 参数对照](../../../eval/verification/module-boundaries-20261208-25lj5q/vector-compat.json)
- 百炼真实模型通过主导购加载 Skill、重开会话、历史摘要后保留正文、专家独立加载四项检查。真实 Tavily 最后一轮四个用例均通过，覆盖目录查价、主导购联网、专家联网和读取网页正文。先前两轮网页提取出现工具错误，其中一个原页面单独重读成功。[Skill](../../../eval/verification/module-boundaries-20261208-25lj5q/skill-release/live.json) · [联网首次失败](../../../eval/verification/module-boundaries-20261208-25lj5q/tavily-live.json) · [原页面复查](../../../eval/verification/module-boundaries-20261208-25lj5q/tavily-page-recheck.json) · [后续失败](../../../eval/verification/module-boundaries-20261208-25lj5q/tavily-final.json) · [最终联网结果](../../../eval/verification/module-boundaries-20261208-25lj5q/tavily-release.json)
- 本机缺少专用演示账号环境变量，真实 Java 下单和取消未执行。[环境检查](../../../eval/verification/module-boundaries-20261208-25lj5q/commerce-smoke-config.json) · [跨模块验收](../../../../verification/module-boundaries-20261208-25lj5q/验收报告.md)

## 恢复本轮改动

在 `agent` 根目录核对两个反向补丁。第一份覆盖本轮源码、测试、脚本与工程导航，第二份覆盖上层工程的两份阅读笔记。实际撤销时去掉 `--check`。两份补丁均已通过反向检查。[工程补丁](../../../eval/verification/module-boundaries-20261208-25lj5q/module-boundaries.patch) · [上层导航补丁](../../../eval/verification/module-boundaries-20261208-25lj5q/parent-navigation.patch)

~~~powershell
git -c core.whitespace=cr-at-eol apply --reverse --check eval/verification/module-boundaries-20261208-25lj5q/module-boundaries.patch
git -C .. -c core.whitespace=cr-at-eol apply --reverse --check agent/eval/verification/module-boundaries-20261208-25lj5q/parent-navigation.patch
~~~
