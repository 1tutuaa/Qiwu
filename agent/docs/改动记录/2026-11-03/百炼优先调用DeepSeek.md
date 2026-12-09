# 百炼优先调用 DeepSeek

导购、搜索和交易专家、摘要与语义审核通过 `ChatModel._create` 请求模型。商城优先使用 `DASHSCOPE_API_KEY`、`DASHSCOPE_BASE_URL` 和 `DASHSCOPE_MODEL=deepseek-v4.1-flash-1017`。当前工作流在百炼 DeepSeek V4 上关闭思考模式，以便在既有工具与结构化输出时限内完成请求。

百炼明确返回欠费且直连模型可用时，请求才改走 `LLM_*` 线路。百炼密钥未配置时也可单独使用直连线路。鉴权、限流等错误正常上报。服务端在新生成的普通、结构化和流式模型消息的元数据中保存实际线路及返回的模型名，可用于核对后续会话。

修改型号可编辑本机 `.env` 的 `DASHSCOPE_MODEL` 并重启。凭据不进入日志和报告。官方说明见[百炼 DeepSeek API](https://help.aliyun.com/zh/model-studio/deepseek-api)和[百炼错误码](https://help.aliyun.com/zh/model-studio/error-code)。

- [修改前测试](../../../eval/verification/bailian-deepseek-20261103-193533/baseline-tests.log)及[Flash 版本测试](../../../eval/verification/bailian-deepseek-20261103-193533/flash-tests.log)。
- [普通与流式真实模型回执](../../../eval/verification/bailian-deepseek-20261103-193533/flash-provider.json)均记录百炼和 `deepseek-v4.1-flash-1017`。
- [原商城地址的 SSE 会话检查点](../../../eval/verification/bailian-deepseek-20261103-193533/flash-site.json)记录同一个百炼型号。真实交易冒烟中，[第一次](../../../eval/verification/bailian-deepseek-20261103-193533/flash-commerce.json)和[第二次](../../../eval/verification/bailian-deepseek-20261103-193533/flash-retest.json)运行均在“去掉这个订单”时要求提供订单号，尚未生成取消卡。脚本已清理两轮合成的待付款订单。
- [允许买家补充单号的完整流程](../../../eval/verification/bailian-deepseek-20261103-193533/flash-with-id.json)通过商品搜索、规则检索、流式回答、创建订单、重复确认、查单和取消。使用独立测试买家。
