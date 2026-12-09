# Agent 分层与职责拆分

将邻助 Agent 的平铺文件按职责分类，并拆开单文件内的模型适配、工具、图流程和 HTTP 业务逻辑，便于扩展与按调用链学习。启动命令保持 `app.neighbor.server:app`；Java 核心并发、事务、前端接口、数据目录和数据库结构不变。

## 当前结构

- `server.py`：4 行启动入口；`bootstrap.py`：应用装配和生命周期，关闭资源使用 finally。
- `api/`：路由、请求模型、SSE 编码与清理。路由只调用用例与转换响应。
- `services/`：会话执行与恢复、确认操作、页面消息投影、共享 Runtime；两个用例共享同一组会话锁和模型槽位。
- `graph/`：builder 只连边；model_node、tool_node 分别处理模型与工具；state、history 保存状态合同与裁剪逻辑。
- `models/`：模型协议和 SYSTEM 提示词分别维护。
- `tools/`：orders、knowledge、actions 按业务分类；registry 显式注册白名单；schemas 校验参数；context 传递固定调用标识。
- `rag/`：documents 解析条款；vector 管理 Embedding/Qdrant 与向量候选；index 做过滤、BM25/RRF 融合和证据输出。
- `persistence/`：Store 管理归属和确认卡；checkpoints 管理原生 saver、图恢复与业务回执。
- `integrations/`：JavaGateway 负责 Java 接口适配；共享 BusinessError 在根目录 errors.py。

内部导入与当前测试、验证脚本已经更新。删除原位置被拆分的大文件，没有同时维护两套实现。各包有职责注释；README 补充阅读顺序和扩展位置。

## 验证

`verification/structure-20261101/contracts.json` 对冻结基线核对：8 个工具的名称、描述、JSON Schema、顺序与 SYSTEM 不变；OpenAPI 完全相同；拆分前写入的失败检查点在新结构下继续，确认卡 ID 保持，用户消息未重复，Java 无写入。并扫描依赖，业务与底层模块不反向依赖 HTTP。

- Agent 33 项测试通过：`tests-release.txt`。
- 真实模型断连恢复：`agent/eval/verification/structure-20261101/disconnect-resume.json`。
- 真实模型规则检索、SSE 增量与确认卡：同目录 `live-stream.json`。在独立 8012 实例和独立数据目录验证新代码；准备后撤销合成草稿，不提交订单。
- 初次测试的直接路由枚举依赖 FastAPI 内部结构，改成从本项目 build_router 取得路由后通过；一次从项目总目录运行 pytest 导致 app 导入路径错误，改回 Agent 目录后通过。接口对比发现恢复路由遗漏说明文本，已补回并复核完全相同。失败记录与修正说明保留在验证目录。

## 学习资料与运行

Word 笔记同步目录职责、调用入口、扩展方法与源码链接；8 个导航锚点有效。原 agent.docx 正在 Word 中打开，保存被文件锁拒绝，因此另存 `学习笔记/agent_分层整理.docx`；Java 笔记保持原样。新版已导出并检查排版。

当前运行中的 Agent 未在本次任务重启，使用原启动方式正常重启后加载新目录；启动入口和端口不变。原结构源码、测试、脚本与笔记基线保存在 `verification/structure-20261101/baseline`，本次无需迁移会话数据库。复原时应整体恢复基线源码与对应导入，不能只还原单个平铺文件。
