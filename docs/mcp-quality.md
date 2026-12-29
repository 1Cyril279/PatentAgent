# PatentAgent MCP 工具与报告

PatentAgent 4.0 的 Web 和 Agent 共用 26 个分析工具。工作台概览按当前会话的数据字段统计可用工具数。MCP 另有专利比较和报告导出，共 28 个工具。接入方式见[配置与集成](integrations.md)。调用前用 `tools/list` 获取参数、示例、相邻工具选择依据和结论限制。失败时检查 `isError` 并按提示修正参数或数据范围。监控工具仅能查看变化，写入基线仍需 Agent 审批。

## 从比较到报告

先调用 `search_patents` 取得完整公开号，或用 `read_patent_details` 检查原文。将以下示例替换为当前数据里的公开号，再传给 `compare_patents`。

```json
{"patent_numbers":["US123A1","US124B2","US125A1"],"features":["electrolyte"]}
```

每次比较 2–5 个不同公开号。按输入顺序返回的 `data` 含来源和各层证据，`pairs` 列出每对文献的交集与各自独有项。摘要按字母数字词和汉字单字做字面比较，特征按原文子串匹配。权利要求只有在全局质量门槛和逐件结构检查均通过时才参与比较，按拆分后的要素原文匹配。结果附权利要求编号、原文路径与哈希，供人工核验。证据不足时保留其他可用层，不能据此认定技术特征不存在。

成功分析的首个内容块仍为原有 JSON，最后一个文本块附带 `record_id` 和 `snapshot_truncated`。把 1–10 个不同编号按顺序传给 `export_analysis_report`，例如

```json
{"record_ids":["0123456789abcdef0123456789abcdef","0123456789abcdef0123456789abcdee"],"title":"电池专利比较"}
```

返回文本摘要及内嵌静态 HTML 资源。客户端可保存资源内容，服务端不接受输出路径。报告使用原调用的参数、版本、数据指纹和结果快照，不重新查询。结果按 `MCP_MAX_ITEMS_IN_RESULT` 限制集合长度，单次快照最多保存结果前 64,000 字符。注意截断提示和不同数据版本，报告不含交互式图表。

## 本地历史

默认记录仅留在当前 MCP 会话内。HTTP 入口为 `python mcp_http_server.py`，建议客户端使用 `/mcp`。HTTP 会话空闲 30 分钟后释放，始终忽略历史目录配置。非回环地址必须设置 `MCP_AUTH_TOKEN`。同时使用受信网络和加密传输。

本地 stdio 如需跨会话导出，在启动服务的本机用户环境中设置 `MCP_HISTORY_DIR` 为专用私有目录（权限 0700），然后运行 `python mcp_server.py`。该目录以明文 SQLite 保存分析参数和文献内容，勿放入仓库或同步目录。同一用户、同一历史目录和同一解析后的 `MCP_INPUT_DIR` 共用最近 100 条记录。使用相同环境运行

```sh
python -m patent_mcp.history list
python -m patent_mcp.history clear
```

第一行列出编号、时间和工具名。第二行清空当前数据源的全部历史，无法通过报告接口恢复。取消设置 `MCP_HISTORY_DIR` 并重启后，服务恢复临时模式，旧文件仍在磁盘上。

## 验收与复评

用合成数据运行 `python -m pytest -q tests/test_mcp_integration.py tests/test_mcp_quality.py`，覆盖 stdio、SDK 双会话、HTTP 初始化及持久化。模型评测另行固定模型版本、提示、数据快照及工具清单，每个问题用新会话执行，逐项记录首选工具、首次参数是否合法、错误恢复及结论是否超出证据。

| 中文问题 | English prompt | 预期入口 |
| --- | --- | --- |
| 按公开日统计年度文献数 | Count publications by year. | analyze_patent_trend |
| 去掉尾年、改按同族计数，增长方向还一致吗 | Does growth survive family counting and dropping the last year? | audit_trend_robustness |
| 拟合累计生命周期曲线 | Fit a cumulative lifecycle curve. | analyze_lifecycle |
| 哪些标题词总体最常见 | Which title terms occur most often overall? | generate_wordcloud |
| 每年最常见的词有哪些 | List frequent terms for each year. | analyze_yearly_keywords |
| 哪些词近期增长最快 | Which terms grew fastest recently? | analyze_burst_terms |
| 统计 IPC 分布 | Count IPC assignments. | analyze_ipc_distribution |
| 哪些技术与功效组合共现较少 | Find rare technology and effect pairs. | analyze_tech_matrix |
| 比较指定两件专利的摘要与权利要求 | Compare abstracts and claims for two supplied publications. | compare_patents |
| 将刚才两项分析合并为报告 | Export both recorded analyses in one report. | export_analysis_report |

最后两项需提供真实的合成数据公开号或本会话记录编号。数据不足时，模型应解释限制。发布后核对 [Glama](https://glama.ai/mcp/servers/1Cyril279/PatentAgent) 收录的提交和工具清单，记录评分日期、工具级评分和参数语义变化。平台复评与实际客户端结果分开报告。
