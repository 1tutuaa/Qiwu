# Langfuse调用追踪

在feat/langfuse-tracing分支接入Langfuse Python SDK 5.1，v0.2.0标签保持原归档提交。

Config读取LANGFUSE_PUBLIC_KEY、LANGFUSE_SECRET_KEY、LANGFUSE_BASE_URL，三项齐全后开启追踪。LANGFUSE_TRACING_ENVIRONMENT默认为development，LANGFUSE_RELEASE默认为working-tree。真实密钥保存在未跟踪的.env，配置模板包含空白字段。

Conversation.run和stream建立根观测，LangGraph CallbackHandler采集图与工具回调。ChatModel的普通、流式和结构化调用补充generation记录，包括实际模型身份、输入工具schema、完整工具调用和输入输出token。JavaGateway.request补充业务请求观测，记录请求方法、路径、body、业务结果与幂等键，省略Authorization。ActionService确认执行单独建链，用同一买家/会话关联。服务关闭时刷出剩余观测。凭据字段及文本中的常见密钥格式做遮罩。

浏览器流式正文保持原事件协议。未配置追踪时走原业务流程。图恢复每次调用独立建trace，通过session关联，图内tool_call_id/action_id关联实际业务行为。本步骤尚未添加Langfuse评分回写、分支故障钩子或30场景批量运行器。

## 云端创建

打开https://cloud.langfuse.com并注册登录，创建组织qiwu和项目qiwu-agent。在项目Settings的API Keys创建项目密钥，将public/secret/base URL填入本机.env。区域地址按页面提供的设置。执行python -m scripts.verify_langfuse校验认证并写一条qiwu.connection-check探针，去云端Traces确认可见。配置改动后重启Agent。

## 验证与限制

85项测试通过。tests/test_tracing.py使用真实SDK内存导出器验证根图、模型、工具和业务子观测共用trace与session，验证禁用模式与凭据遮罩。SDK用量字段调整后相关2项复测通过，uv lock --check --offline通过。

新代码在独立18015端口和临时数据目录完成真实模型冒烟，覆盖商品/规则搜索、SSE、报价、确认订单、重复确认及取消。原有8011服务未重启。证据保存在eval/verification/langfuse-regression-20261104-final.txt和langfuse-smoke-20261104.*。

截至记录时云端配置三项为空，云端认证、实际导出及界面可见性待用户填写配置后验证。现有测试不代表云端连通。追踪会把模型上下文、商品/订单工具输入输出写入所配置的云端项目，测试使用合成资料。

恢复可切回v0.2.0代码和该版本uv.lock后同步依赖，或将三项追踪配置留空。当前分支变更尚未推送GitHub。
## 云端验收更新

2026-11-04用户填入云端配置后，认证通过，qiwu.connection-check探针已由observations v2 API读回。重启8011 Agent并更新本机进程登记。

真实对话派出两个搜索专家，云端证实两分支时间重叠；记录可读模型输入输出、实际模型身份及token用量。随后核对准确SKU并准备合成报价，未点击下单，测试报价卡已尝试拒绝清理。

云端验证中补充agent角色观测和tool.execute实际执行观测，Java请求关联到对应工具父观测并带tool_call_id；复测85项通过。最新独立真实报价对话有29条观测、3条generation，云端断言模型位于agent.main下，java.request位于tool.execute.prepare_order下通过。正式30场景仍未运行。

证据见eval/verification/langfuse-cloud-confirmed-20261104.json、langfuse-cloud-parent-verified-20261104.json和langfuse-cloud-regression-20261104.txt。Langfuse v5读取使用observations.get_many指定io/model/usage字段组，旧traces查询接口已返回410。
