# Qdrant 原生商品筛选

## 需求与范围

用户要求将商品筛选条件直接交给 Qdrant，代码清楚、补注释并同步笔记。
随后收紧测试范围：现有评测有问题，先做简单验证，不跑全量。
因此本次只执行针对性契约检查、5 条查询和一次真实模型搜索，保留原题集和原报告。

## 实现

- `catalog/filters.py` 定义 ProductFilter。Python 的 matches 与 Qdrant 的 to_qdrant 使用同一组价格、类别、商品类型、材质及容量条件；缺少材质不能满足“排除塑料”，缺少容量不能满足最低容量。
- `catalog/search.py` 在 BM25 前用条件筛选，向量分支直接传 Qdrant Filter，不再传合格 SKU 列表。返回后保留当前目录映射和资格防御检查。
- `catalog/documents.py` 的 index_payload 保存 priceCents、productType、material、hasMaterial、capacityMl，以及版本和类别。规则文档实现同一 payload 接口，保持规则筛选逻辑。
- `rag/sync.py` 维护筛选字段索引；新集合在写点前建索引，旧集合补齐缺少的索引。同步旧点时补齐新 payload，容量/类型等纯属性变化不重编码；商品正文原本包含参考价，因此改价仍更新向量。
- `rag/vector.py` 支持独立 Qdrant URL、API Key 和集合前缀。旧 eligible_ids 参数删除，调用方、测试和评测适配器同步更新。
- `Config.load()` 默认连接 127.0.0.1:6333，SHOP_QDRANT_URL=local 可显式使用嵌入式开发模式。直接 Config() 仍适合隔离单测。服务连接失败沿用 BM25 降级，不暗中切换另一个本地库。
- `compose.qdrant.yml` 固定 Qdrant 1.19.2、仅绑定本机 HTTP 端口、使用命名数据卷。另提供 Windows 官方程序启动脚本，隐藏启动窗口并保存进程号和日志。
- 远程评测集合使用独立随机前缀，避免冻结目录同步影响生产集合。小范围验证结束后删除自己创建的测试集合。

## 环境与失败记录

本机 Docker 引擎启动后一直等待内部控制接口，本次没有用 Docker 完成服务验证。
改用官方 Qdrant v1.19.2 Windows 发行包；已核对发行包大小及 GitHub 提供的摘要。

首次服务验证因项目长路径加集合名导致索引目录错误，原始服务日志保存在
`eval/verification/qdrant-filters-20261116/quick-check/server-path-failure.log`。
短集合名的建索引检查成功。随后将 Windows 存储路径移到 `%LOCALAPPDATA%/QiwuQdrant`，
复测恢复正常。原失败记录保留，没有覆盖成成功报告。

## 小范围验证结果

- 19 项相关测试通过：检索及融合 6、原有同步契约 4、评测器契约 4、新字段过滤与迁移 2、知识检索兼容检查 3。
- 新过滤测试在真实本地 Qdrant 中核对 12 组条件，包括零价、边界值、缺失/空材质、排除条件、容量、类型、类别及组合条件。
- 旧 payload 补齐、容量/类型更新、改价和删除商品的同步检查通过。
- 独立服务中建立了全部 7 个商品 payload 索引；5 条查询的数据库合格集合与 Python 集合完全一致，返回 SKU 及顺序与旧报告一致。
- 真实模型成功调用一次商品搜索，走独立服务混合路径，返回商品均不超过买家明确的 30 港元上限。业务接口使用冻结替身，不是 Java 联调；模型能正确区分原味薯条与作为参考的紫薯条。

| 查询 | 旧报告三次中位数 | 新字段过滤：本地模式一次 | 新字段过滤：独立服务一次 |
|---|---:|---:|---:|
| 去边麦面包，全目录 | 4791.15 ms | 135.26 ms | 63.62 ms |
| 珍珠米，类别＋价格 | 770.07 ms | 119.31 ms | 14.08 ms |
| 薯条，类别＋价格 | 649.46 ms | 117.75 ms | 13.27 ms |

另两条精确 SKU / 零预算查询正常。新值仅单次预热后检查，旧值来自历史记录；
用途是确认瓶颈消除及接口正确，不是严谨的性能提升比例或全量质量评测。
记录在 `eval/verification/qdrant-filters-20261116/quick-check-r2/report.json`，
真实模型轨迹在同目录 `QDRANT-SMOKE-r1/`。运行期间生产检索源码指纹稳定。

## 限制与后续

本次未调嵌入模型、RRF、分数门槛和自动类型推断；“糖/包装/罐装”的类型误判
仍需独立处理。按用户要求，没有运行 80 题全量复测，也不生成新的准确率提升指标。
商品目录是参考价，实时库存和成交金额继续由 Java 报价核验。

独立服务上的集合由一个目录快照负责同步；多环境须不同前缀。首次正式启动会为
生产集合建库，本次验证集合已清理，不会把测试集合当成正式服务数据。

## 启动与恢复

Docker：`docker compose -f compose.qdrant.yml up -d`。
本机 Windows：`./scripts/start_qdrant_windows.ps1`；当前服务已在 6333 运行。
API Key 留空仅用于本机访问，远程服务按实际配置 SHOP_QDRANT_API_KEY。
停止 Windows 服务前应核对 `data/qdrant-server/process.pid` 对应程序是本项目 qdrant.exe。

改动前 11 个核心文件和指纹保存在 `eval/verification/qdrant-filters-20261116/baseline/`。
恢复时按这些文件逐项对照，不能重置工作区其它未提交改动。嵌入式旧数据未被迁移脚本覆盖，
新服务使用独立目录；切回本地开发模式只需配置 SHOP_QDRANT_URL=local。
