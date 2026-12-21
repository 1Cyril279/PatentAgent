# 百万级单机优化逐项复核

本轮开发结果与测试记录见[39 项任务逐项验收](million-capacity-acceptance.md)。

基线为 V3.3.2（f936fad），复核对象为 codex/million-capacity 的 261fd5d，另列本轮工作区补丁。下表按下午的[方案](https://chatgpt.com/space/page_8505f0e18c94819193d606ecc026e9b5)、[39 项清单](https://chatgpt.com/space/page_2327a82149b481919ba4fdec27185610)和[验证矩阵](https://chatgpt.com/space/page_5a82913b82848191a19ac058d4df6928)核对。链接可能需要原账号权限。

“已实现”指主要代码路径已具备，末列仍需验证。“部分”指存在具体实现缺口。“待验收”指主要交付物是实验或发布记录。原清单要求新增断言、原有检查和对应提交记录齐备才勾选。分享对话的 107.56、8.51、8.94 秒仅作历史线索，未计入本机测量。没有把本地原有的启动探针计入分支成果。

| 编号 | 基线判断 | 源码或测试依据 | 剩余工作或验收条件 |
| --- | --- | --- | --- |
| A1 | 已实现 | scripts/benchmark_tool_runtime.py 的 _observe、benchmark_metrics.py、ci.yml 失败上传 | 注入第二段失败和单路超时，核 Windows 峰值 |
| A2 | 部分 | test_trend_evidence_v4.py 覆盖 24 组合，engine/trend.py 有两段计时 | 补独立准入、返回计时和同机工作线程剖析 |
| A3 | 已实现 | engine/trend.py 投影、最早日期与增量摘要，957ae40 | 持续对照跨年、缺日期、非 ASCII 的顺序及字节 |
| A4 | 已实现 | tools/base.py 的 _finish 复用同范围审计，storage/datastore.py 支持传入审计 | 用调用计数锁定一次审计和一次指纹，验证旧证据失效 |
| A5 | 待验收 | benchmark_tool_runtime.py 支持 single、mixed 和四路逐年断言 | 同机交替旧新五轮、无复用对照、同提交 CI 与内存记录 |
| B1 | 已实现 | tools/review_tools.py 和 test_trend_evidence_v4.py 检查页外成员与当页原文 | 复核跨会话、跨版和连续页 |
| B2 | 部分 | services.py 共用快照，dataset_runtime.py 载入合并，columnar.py 缓存覆盖率 | 内存库目录与快捷工具仍需按请求统计扫描次数 |
| B3 | 部分 | tools/runtime.py 有界池、完成回调归还名额；base.py 分阶段提交 | 准备和收尾超时、批次取消及饱和时心跳；分阶段仍需重复准入 |
| B4 | 部分 | tools/base.py 分开记录范围与抽样，orchestrator.py 阻止资源错误重试 | 核对三入口排队、超时及历史回放，展示上限独立验收 |
| B5 | 已实现 | retrieval/vector_store.py，test_search_filter_contract.py 有集合扫描次数与同分删除测试 | 复测四档命中和临时索引释放 |
| C1 | 部分 | datastore.py、columnar.py 有按列、批、位置读取；benchmark_import.py 独立生成 | 补多种宽度的字段长度分布及预期值清单 |
| C2 | 部分 | google_patents、uspto、wos_adapter 有迭代入口，importer.py 限非流式 32 MiB | 其余格式逐项检查，补截断、超长单行及并发诊断 |
| C3 | 部分 | engine/adapters/staging.py 暂存、关联和稳定归并 | 关联申请证据放大后重新核算组和批次字节，核对零文献发布 |
| C4 | 部分 | storage/columnar.py 写分区、摘要与清单，test_capacity.py 校验损坏 | 热列与原文仍共用分区文件；补不同压缩和全字段对照 |
| C5 | 部分 | dataset_publication.py 发布，dataset_runtime.py 合并冷载和按字节淘汰 | 加载后才淘汰，补并行峰值、崩溃恢复和 A→B→A |
| C6 | 部分 | columnar.py 的 estimate_working_mb 与 engine/citation.py 图预算 | 固定行系数低估全量长摘要；补联合预算、缩批或落盘及边界校准 |
| C7 | 部分 | routes/datasets.py 的 _directory_worker 及 DatasetsPage.tsx | 清单和磁盘预检、执行中取消与后台写线程清理、重启恢复 |
| C8 | 部分 | data_sources/connectors.py、hub.py 和 test_source_hub.py 有游标、版本与分页 | 验 1/10/100 页转换量、租约和重复发布结算，检查合并结果复用 |
| D1 | 部分 | columnar.py 的 filtered_by_scope、_audit、_identity | 热列仍整体驻留，补跨分区同族次序和覆盖门槛 |
| D2 | 部分 | engine/trend.py、tools/review_tools.py 可用投影复核与分页 | 仍需全局投影和桶复算，缺持久分桶定位与百万页延迟证据 |
| D3 | 部分 | engine/ipc_analysis.py 分批归并，country_tool.py 和 lifecycle_tool.py 使用投影 | 其余投影仍需整列，补三种 IPC 模式跨批及时间缺口 |
| D4 | 部分 | advanced_tools.py 的 EntityPortfolioTool、FamilyGeographyTool 按批遍历 | 全局键状态需限制，补局部榜外全局第一及地域门槛 |
| D5 | 部分 | retrieval/sharded.py 全局词表与分片排名，search_tool.py 后台任务 | 视图重建导致重试失去索引，补同范围复用及隔离，测冷建与热查 |
| D6 | 已实现 | search_tool.py 按号定位、可选模型预算与回退，test_sharded_retrieval.py 对照顺序 | 验原文行组读取量、离线模型和跨专利比较 |
| E1 | 已实现 | clustering_tool.py、tech_matrix_tool.py 先选行，engine/tech_matrix.py 复用稀疏计数 | 验 3000/5000 边界、稀有层及前五证据 |
| E2 | 部分 | nlp_tool.py、review_tools.py 批读文本，test_nlp_document_frequency.py | 核对跨工具分词复用、双轴同文献与原文偏移 |
| E3 | 部分 | citation.py 和 network_analysis.py 有预估或限制 | CitationNetworkTool 仍把批次转成完整列表，缺高入度分块归并和落盘 |
| E4 | 部分 | valuation_tool.py 和 roadmap_tool.py 缩窄投影 | 尚未共用只读关系，估值仍全量复制摘要，补评分与敏感性预算 |
| E5 | 部分 | advanced_tools.py 的 _bootstrap 用稀疏权重，competitor_evolution.py 优化聚合 | 每轮仍生成全量抽取数组，核 0/200/边界与同分端点 |
| E6 | 部分 | LegalStatusTool 分批事件，ClaimElementsTool 可按号读取 | 未指定范围仍取整列，补结构门槛和版本对照 |
| E7 | 部分 | monitoring.py 提交前复核，advanced_tools.py 查命中原文 | 搜索审计仍排序完整余集，补跨版并发和资源拒绝后基线不变 |
| F1 | 已实现 | agent/orchestrator.py 白名单摘要，patent_mcp/server.py 复用来源版本 | 测固定响应下首事件、提示大小及历史隔离 |
| F2 | 部分 | server.py 最终文本分批持久化，conversation_store.py 批写与回放 | 对实时小片段的等待上限、终态失败及跨页重放做故障测试 |
| F3 | 部分 | App.tsx 和 conversation_store.py 按页读取历史 | 已加载历史仍累积挂载，需测首屏请求与多页驻留 |
| F4 | 已实现 | App.tsx 按帧刷新，EChartCanvas.tsx 离屏释放 | 浏览器测终态缓冲、重绘和实例数 |
| F5 | 已实现 | conversation_store.py 的 report_detail、report_versions 和 routes/reports.py | 100 轮选 1 轮时计数解码，核跨版许可、转义及耗时 |
| G1 | 待验收 | benchmark_capacity.py、benchmark_import.py 有阶段断言和部分指标 | 缺分层全工具结果、长文本和高引证、进程树与临时磁盘峰值 |
| G2 | 部分 | ci.yml 常规十万基准和失败上传，test_ci_scope.py 检查触发 | 计划或手动任务尚无独立容量报告，补复杂度及同环境比较 |
| G3 | 部分 | windows/build.py 检查开发依赖与关键文件 | release.yml 未见同提交性能必过约束，需 Windows 包内离线重开、下钻与失效验证 |

## 本轮补丁的验收边界

- A1 用合成异常检查已完成阶段记录和异常传播。回退时仅移除新增测试。
- B3 验证只读筛选和收尾受限、取消后停止后续读取。回退时恢复原超时边界，保留线程退出才释放名额的约束。
- C3 每次关联申请证据都按 UTF-8 序列化字节计入 64 MiB 合并组上限。输出批次在加入下一组会超过 16 MiB 时提前写出，单组保持完整。受管源在扫描前后比对哈希。回退时暂停新导入，保留既有版本和来源文件。
- C7 复制、解析或验证被外部取消时，等工作线程结束后再清理暂存目录。发布阶段仍由原事务处理。显式清单异常及空间不足应在发布前失败。若需回退，暂停使用目录导入，保留受管源和旧版本。
- D5 对同一根存储、相同行序的重试复用索引，隔离不同根与顺序。回退时恢复按视图缓存，丢弃派生索引即可。

优先继续处理 C3/C6/C7 的内存、磁盘与清理，再补 A5 和 G1–G3 记录。不得依据本表自动发布或刷新金样。

## 首轮实测记录

基线为 `261fd5d` 加首轮未提交补丁，运行环境为 macOS arm64、Python 3.13.14，线程设置与 CI 一致。本节数据采集在第二轮 C3、C7 补丁之前。

- pytest 通过 431 项，跳过 1 项 Windows win32crypt 测试。契约与方法校验均通过。
- 十万条 `benchmark_retrieval` 首查耗时 1.726 秒。
- 十万条 `benchmark_tool_runtime` 五个冷进程同参四路分别耗时 4.4148、4.1821、4.2287、4.1990、4.1537 秒。首轮启用 `--extended`，单路 1.0784 秒，异参四路 4.1551 秒。首轮可能与全量测试重叠，未交替运行旧版。
- `benchmark_capacity --records 1000000` 合成投影构建 12.4701 秒，重开 3.6624 秒，趋势 1.6497 秒，国家 0.0325 秒，生命周期 0.071 秒，IPC 0.6752 秒。单进程峰值 607.88 MiB。真实宽表导入、全工具和 Windows 仍需单独验证。

## G1 小样本增长词验收

合成数据按 25 个年份循环分配，1,000 条时每年只有 40 条，1,229 条时只有 4 个年份达到 50 条，1,230 条起至少有 5 个年份达到 50 条。扩展基准独立计算预期，仅在年度不足且增长词工具明确因这一项门槛拒绝时记录 `limited` 和 `expected=true`。意外成功、资源异常、字段缺失、其他拒绝原因或达到门槛后仍被拒绝均判失败。索引构建失败独立记录。生产工具门槛保持原样。回退只需恢复原基准判定，保留既有测量记录。
