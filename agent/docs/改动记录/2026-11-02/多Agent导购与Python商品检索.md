# 多 Agent 导购与 Python 商品检索

主导购按需派发搜索和交易任务。复用 Globex 的 task_dispatch 合同、私有专家上下文、证据核验、BM25 和 RRF 排序。父图按顺序提交各次派发的结果，专家共用买家身份、会话、整轮模型预算与时间限制。交易专家生成确认卡，用户确认后由 Java 创建或取消订单。普通商城首页继续使用原购物流程。

代码入口为 `app/commerce/graph/builder.py`、`app/commerce/agents/dispatch.py` 和 `app/commerce/catalog/search.py`。Python 从 `knowledge/catalog/products.json` 读取 SKU 资料和参考价，在合格商品上执行 BM25 与 Qdrant 向量召回，用 RRF 合并后可接专用 HTTP 精排。选购依据由条款 RAG 返回。导购商品搜索及精确 SKU 读取均不依赖 Java 商品接口。会话认证、交易报价、订单查询与用户确认沿用 Java。

本机已安装固定版本的中文 BGE 小模型，首次安装命令为 `python -m scripts.install_catalog_encoder`。权重位于 Agent 数据目录，模型只读且由商品、条款两个索引共享。Reranker 端点和模型名均已配置时才启用 HTTP 精排。当前本机使用真实本地向量和 RRF。参考目录由 Python 单独维护，新 SKU 或商品资料变更时需要同步这份目录。

**验收**　55 项 Agent 测试、20 项前端测试和前端构建通过。真实本地向量的冻结诊断为商品 19/19、条款 10/10。最初的商品向量诊断为 12/19，近邻检索会为无合格匹配的问题返回低分项。为明确品类添加结构化过滤，并仅对本地 BGE 的余弦分数设置 0.45 起始门槛后完成复测。这组输入参与了诊断和调节，不能作为独立泛化成绩。额外探针覆盖“夜间照明”等纯语义命中，也保存了“深夜照明”等无结果问法。

真实模型通过 SSE 完成搜索专家推荐与引用、交易专家报价、重复确认回原订单、订单查询及确认取消。浏览器验收验证参考价、专家步骤、引用与刷新恢复。首次隔离静态服务器使用了 Windows 的 text/plain JS MIME，浏览器拒绝模块，修正验收服务器的内容类型后通过。普通页面使用原 Vite 服务。全量基线对照中 333 个后端源码与资源文件均一致，学习文档保持原版。

[完整汇总](../../../../verification/multiagent-20261102/summary.json) · [冻结评测](../../../../verification/multiagent-20261102/eval-final/report.json) · [真实模型](../../../../verification/multiagent-20261102/live-final.json) · [浏览器复测](../../../../verification/multiagent-20261102/browser-final.json)

本轮修改前的 Agent 源码保存在 `verification/multiagent-20261102/baseline`。已有会话未完成的旧 tools 节点可以完成原调用。当前常驻 8011 进程替换被自动审批拒绝，新版运行验证使用独立端口与临时会话库。需要在本机按项目正常停止、启动流程载入新代码。
