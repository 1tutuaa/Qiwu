# SSE 流式输出

网页聊天与恢复接入真实模型流：文字边生成边显示，工具进度、规则引用和确认卡随事件更新，完成时以检查点导出的完整结果校准页面。Java 抢单、资金、事务与确认执行逻辑不变。

## 调用链与文件

`Assistant.send/resume → client.streamRequest → fetch POST → server.stream_chat → Conversation.stream → graph.astream(custom) → ChatModel.reply_stream → stream=True`。正文通过 `get_stream_writer` 发送，`sse.py` 负责事件编码、64 项队列、15 秒心跳和断连清理；前端 `sse.ts` 处理 UTF-8 跨包、CRLF 与完整帧。代码中的中文注释解释这些边界。

模型工具参数按 index 拼接完整且 JSON 校验通过后才执行工具。`action` 仅在确认卡持久化后发送，Java 写入仍需点击确认。鉴权和会话归属在响应头前校验；流中错误脱敏，终止但保留检查点。

原 JSON 接口保留。关闭页面或切换身份会取消请求；失败时读取会话，用户显式继续。当前实现保存步骤和消息，不持久化逐段事件，因此不提供 Last-Event-ID 补读，当前未完成节点可能重新生成。响应关闭缓存与代理缓冲，额外部署代理也需对应配置。

## 验证与证据

- Agent：33 项测试通过；前端：20 项测试通过；TypeScript 与生产构建通过。
- `agent/eval/verification/sse-20261101/live-stream-ready.json`：真实模型经 5174 代理完成规则咨询与卡片准备，首段分别约 2062 / 1780 ms，结束约 2566 / 2318 ms；随后撤销测试草稿，没有提交 Java 订单。
- `verification/sse-20261101/browser-result.json` 与截图：浏览器在 done 前观察到 131 次文字更新，来源展示正常。
- `agent/eval/verification/sse-20261101/disconnect-resume.json`：独立实例验证收到首段后真实网络断连，锁释放，可从检查点恢复，引用保留且用户问题不重复。
- 第一次真实代理测试遇到服务启动尚未就绪，失败报告 `live-stream.json` 保留；确认健康后复测通过。独立实例初次误用共享 Qdrant 目录导致启动失败，已改为独立数据目录后通过。
- `学习笔记/agent.docx` 更新 SSE 主链、事件与分支、方案对比、代码索引；沿用八个主节点和原链接，渲染后检查。Java 笔记不改动。

## 运行与恢复

基线位于 `verification/sse-20261101/baseline`。源码修改后需重启 Agent，前端由 Vite 热更新。当前服务已运行 SSE 主体；最后补充的取消域清理在独立实例验证通过。自动审批拦截了重启当前 Agent 的操作，未提供细化原因，因此当前服务保持运行；最后的清理修正在下次正常重启后生效。可以使用总目录 `stop-local.cmd` 与 `start-local.cmd` 完成正常重启。

撤回代码时应成对恢复前端与 Agent 基线，避免页面调用不存在的流接口；本次不修改业务数据库结构。
