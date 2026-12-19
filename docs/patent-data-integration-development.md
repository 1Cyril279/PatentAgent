# PatentAgent 全球专利数据接入与管理中心开发文档

开发方案与当前版本存在差异。实际路由、配置、限制和上线前验证项见[数据源管理中心操作与部署说明](data-source-hub.md)。

**交付范围**　P0–P5 设计与验收基线，供前端、后端、测试和部署人员使用。本文描述拟开发行为。现有实现以文中引用的仓库文件为准。外部接口仅查阅公开资料，未使用真实凭据验证，未产生采购承诺。

## 1. 产品目标与交付顺序

用户可以在同一个工作台中检索全球专利、按公开号补全资料、订阅专题，并按国家和时间回填本地库。中国公开文献优先验证。管理员能看见每条数据来自哪里、缺什么、用了多少额度、失败后如何继续。

|阶段|用户可验证的结果|先决条件|完成证据|
|---|---|---|---|
|P0 数据验证|知道每个来源能取哪些中国和海外数据|授权样本与测试预算|来源卡、字段覆盖报告、不可用原因|
|P1 公共基础|保存一个数据源并在预算约束下测试|P0 最小样本|迁移演练、密钥脱敏、并发预留测试|
|P2 在线获取|检索中国专利、补全一条详情并发布成数据集|P1|端到端样本、旧 EPO 回归、可重放结果|
|P3 管理中心|通过界面接入 REST、远程 MCP 和可信本地包|P1 契约与 P2 样例|配置往返、版本切换与回滚录像或测试报告|
|P4 持续同步|专题和年度数据并存，后台可续传|P2 发布链及 P3 任务入口|断电恢复、重叠任务、漏跑补偿报告|
|P5 路由与上线|按策略切换、核账、排障、回退|P1–P4|故障注入、预算对账、发布与恢复记录|

已确定的范围包含免费、付费、官方、第三方和自建来源，内置适配器、自定义 REST、远程和本地 MCP 均可配置。后台服务按需启用。管理员控制重试、优先级、故障切换和预算，默认禁止自动产生费用。以下接口名、表名、阈值及控件位置是建议实现，验收以行为为准。

## 2. P0 数据来源与可用性验证

### 2.1 Glama 项目如何取数

|实证项目|数据路径|PatentAgent 对应决策|
|---|---|---|
|[KunihiroS](https://glama.ai/mcp/servers/KunihiroS/google-patents-mcp)|通过 SerpApi 搜索 Google Patents，支持国家、申请人、日期与翻页|优先实现 HTTP 检索模板，详情另验|
|[tushariitr-19](https://glama.ai/mcp/servers/tushariitr-19/patents-mcp/tree)|在 Google Patents 公开数据集上执行 BigQuery 查询|按条件回填，复用 Google JSONL 适配器|
|[deeparchi-ai](https://github.com/deeparchi-ai/patent-mcp-server)|可用 BigQuery 查中国关键词和 CPC，Firecrawl 补充发现，详情走 Google Patents 页面|把发现、详情和网页提取拆为独立能力，禁止隐式付费回退|
|[Raw1mage](https://glama.ai/mcp/servers/Raw1mage/patentmcp/tools/patent_search)|按能力及配置选择来源，记录尝试|来源选择保留原因与上游标识，避免同源重复重试|
|[riemannzeta](https://glama.ai/mcp/servers/riemannzeta/patent_mcp_server/tools/odp_get_dataset)|查询美国 ODP 批量数据产品|产品目录、文件下载、解析和发布分别跟踪|
|[RilaFish](https://glama.ai/mcp/servers/RilaFish/google-patents-prior-art-mcp)|本地 Node 包装器调用托管 Apify Actor|本地进程也须披露云端接收方及用量|
|[PatSnap](https://glama.ai/mcp/servers/patsnap/mcp/tree)|商业专利数据库，通过工具提供检索与分析|按区域、账号和产品分别验证，不能直接套用其他站点授权|

Glama 用于发现候选。项目页面、可连接的服务地址、供应商数据权限和本地软件安装资格分别记录。一个项目可以依赖多个上游，多个项目也可能共享同一上游。每个操作登记 upstream_id、quota_pool_id、数据接收方和费用单位。

### 2.2 接口实施清单

|来源与依据|请求、认证及输出|接入限制与验证动作|
|---|---|---|
|[CNIPA 数据服务答复](https://www.cnipa.gov.cn/jact/front/mailpubdetail.do?sysid=12&transactId=496965)|注册后按获准的产品导出，保存批次清单、文件摘要、公开日期范围|先取得样本并核对 schema。未确认通用公众 REST，不能把网页地址当 API。合同接口按授权文档另建模板|
|[Google 专利数据](https://github.com/google/patents-public-data) · [BigQuery 成本](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)|云项目与最小权限身份。检查 patents-public-data.patents.publications 的实际 schema，参数化查询 country_code、publication_date、publication_number、title_localized 等，导出 JSONL|先 dryRun，再设置 maximumBytesBilled。LIMIT 和国家过滤不保证节省扫描量。验证最近公开日期、中文字段和查询费用|
|[SerpApi 检索](https://serpapi.com/google-patents-api) · [详情](https://serpapi.com/blog/export-patent-details-from-google-patents-to-csv-using-python/)|服务端请求 GET https://serpapi.com/search.json，engine=google_patents，传 q、country、page；详情用 google_patents_details 和搜索返回的 patent_id。密钥在发送时注入|分别计量检索、翻页和详情。实测翻页边界、空结果、缺失字段。禁止记录带 key 的 URL，不默认允许批量留存|
|[智慧芽 D009](https://open.zhihuiya.com/devportal/api-reference/search/patent/query-search-patent-detail) · [MCP 工具](https://open.zhihuiya.com/devportal/guides/mcp-tools)|按[认证指南](https://open.zhihuiya.com/devportal/guides/first-request)使用 Bearer。POST https://connect.zhihuiya.com/search/patent/query-search-patent-detail，按操作 schema 传检索式和分页，核对摘要、权利要求等字段|单独验证中文原文、同族、引用、全文权限、翻页和缓存条款。未获批的操作保持禁用|
|[EPO OPS](https://www.epo.org/en/searching-for-patents/data/web-services/ops)|复用现有 OAuth、CQL 与 GET /3.2/rest-services/published-data/search/biblio，使用 X-OPS-Range|现有单任务最多 1,000 条，集合不全不发布。真实账号待验。保留配额头，不能据题录推断全文可得|
|[USPTO ODP](https://data.uspto.gov/) · [注册说明](https://www.uspto.gov/subscription-center/2026/register-access-usptos-open-data-portal)|按账号产品授权查询产品元数据，选文件、核验大小与校验值，复用 grant XML 或 Patent File Wrapper JSON 解析|产品 ID、请求头与下载地址从当前产品说明取得。申请事件不伪装成授权公告，不假设旧 PatentsView 端点仍可用|
|[Lens](https://support.lens.org/knowledge-base/lens-patent-and-scholar-api/) · [WIPO](https://www.wipo.int/en/web/patentscope/data/index)|Lens 授权检索与分页。WIPO 按获批的 PCT 数据产品接入 SOAP 或 SFTP|分别核验试用、长期调用、批量留存范围。SOAP 和文件传输使用专用适配器|
|自建与其他服务|REST 模板或 MCP 工具映射，独立设置网络范围和凭据|不支持的认证、二进制和复杂游标交由专用适配器，界面显示原因|

### 2.3 先证明能取到数据

1. 建立来源卡，记录文档版本、验证时间、账号环境、测试者、地区、操作、费用上界、可留存字段和删除期限。分开记录文档已核实、已实现、已授权、已实测。凭据存在不等于验证成功。
2. 建议以获准的公开文献建立对照集。中国至少 30 条，覆盖发明公开、授权、实用新型、外观设计及不同年份。US、EP、JP、KR、WO 各至少 5 条。保留原文链接和已知字段，缺少适用权利要求的文种不计入该字段分母。
3. 对每个候选运行关键词、申请人、分类号、已知公开号、无命中、边界日期和跨页查询。比较规范化号码、语种、全文截断、同族、法律事件时点及图纸链接。对文件产品核对清单、压缩包、记录数及重放结果。
4. 输出每来源每操作的命中数/适用样本数、非空率、与对照一致率、最新公开日期、P50/P95 延时、每百条费用和失败分类。采样记录请求次数，不用小样本宣称全球完整率。
5. 上线门槛建议为对照集身份错配为零、无越权留存、费用有界、分页无静默丢失。未验证字段标“未知”。中国检索与按号详情至少各有一条实测路径后才能标为可用。若无可用账号，保留文件流程并列出未通过的门槛。

## 3. P1 架构与持久化

### 3.1 现有代码和改造位置

|现有位置|变更说明|
|---|---|
|server.py、patent_agent/api/routes/acquisitions.py|在现有路由旁注册数据源、任务、目录和策略路由。保留 /api/sources 和 /api/acquisitions。修复列表把全局最后一次任务状态写到 EPO 的逻辑，按实例和操作取最近结果|
|patent_agent/application/acquisitions.py|提取 EPO 客户端、错误分类、脱敏和确认机制。保留旧模型 extra=forbid 和 1,000 条限制。新请求走独立模型|
|storage/conversation_store.py、server.py 启动流程|保留旧 acquisitions 表。新队列使用独立表，禁止 mark_inflight_interrupted 批量重置新任务。后台进程不启动整个 Web 应用|
|engine/adapters/{canonical,google_patents,uspto}.py、models/patent.py|复用文件解析及 PatentRecord v4。新增标准化映射和字段证据，保持旧 JSONL 可重放|
|patent_agent/application/dataset_publication.py|复用 publish_dataset 和不可变数据集版本。增加按数据集的跨进程发布互斥、恢复核对和唯一提交记录|
|mcp_server.py、mcp_http_server.py、patent_mcp/server.py|继续提供入站服务。另建出站客户端，独立管理会话、超时和子进程。验证 pyproject.toml 的可选 MCP SDK 版本，缺包仅禁用相应能力|
|frontend/src/App.tsx、features/settings/SettingsPage.tsx、features/datasets/AcquisitionPanel.tsx|增加管理入口和来源选择，移除新建任务写死的 epo_ops。旧 EPO 表单保留作为兼容路径|
|frontend/src/api.ts、types.ts、i18n 及新增 features/dataSources|统一类型、请求、缓存失效、双语文案和错误展示。数据源凭据与现有 LLM 配置分离|

### 3.2 一次请求的责任边界

    数据集页 / 管理中心
        → FastAPI 鉴权、校验、预览与确认
        → 任务队列 → 来源选择 → 预算预留 → 内置 / REST / MCP
        → 正规化、字段证据、分片检查点
        → 暂存区 → 完整性核验 → 发布不可变版本 → 现有检索与分析
        ↘ 每次调用记录用量、失败原因和审计事件

建议新增 patent_agent/application/data_sources/，分为 registry、policy、budget、mapping、scheduler、publisher。外部协议放入独立 connectors 包。调度器只能通过统一调用入口访问适配器，连接测试和后台调用也不能绕过预算。对无留存许可的响应，仅允许在授权范围内临时展示，不进入发布链。

|适配器操作|输入|输出和约束|
|---|---|---|
|describe / probe|实例版本、操作、可选测试样本|操作清单、健康状态、字段、费用与限制。优先执行无计费握手|
|estimate|规范查询、目标字段、最大页数|估算值、可执行上界、计量单位、有效期。未知与零分开|
|search / fetch_detail|查询或公开号、语言、游标|标准记录、证据、下一游标、总量是否可信、实际用量|
|list_batches / fetch_batch|时间区间、产品、检查点|文件清单、摘要、源快照和分片结果|
|close / cancel|调用标识|停止后续请求并释放资源，已发出的请求仍须结算|

### 3.3 SQLite 增量模型

沿用会话库和 aiosqlite。下表是拟新增的逻辑表，每张表默认含 id TEXT 主键和 UTC 创建时间。标为版本的记录只追加，关联列启用外键。时间统一存 UTC，日期区间保留来源的日期语义，金额以币种最小单位整数保存。JSON 字段经版本化模型校验。

|表|主要列|约束与索引|
|---|---|---|
|source_instances|name, kind, enabled, current_rev, secret_ref, archived_at|名称唯一，停用保留历史，凭据只存引用|
|source_revisions|source_id, rev, config_json, mapping_json, schema_hash, package_version|唯一 (source_id, rev)，任务固定版本|
|source_capabilities|revision_id, operation, region, upstream_id, quota_pool_id, permissions_json, status, verified_at|唯一 (revision_id, operation, region)，记录授权到期与实测结论|
|routing_policies|name, rev, rules_json, allow_paid, effective_at|唯一 (name, rev)，策略变更使预览失效|
|sync_plans|dataset_id, query_json, cron, timezone, enabled, watermark, next_run, policy_id|索引 (enabled, next_run)，保存时区与时间窗口|
|sync_runs|plan_id, scheduled_at, request_key, snapshot_json, state, owner, lease_until, generation, next_attempt_at|request_key 唯一，计划触发另设唯一 (plan_id, scheduled_at)，索引 (state, next_attempt_at)|
|sync_parts|run_id, range_key, upstream_id, checkpoint_json, expected, received, checksum, state|唯一 (run_id, range_key)，切换上游时新建尝试并清除游标|
|source_attempts|part_id, revision_id, seq, provider_request_id, reason, duration_ms, status, usage_json|唯一 (part_id, seq)，索引 (revision_id, created_at)|
|budget_buckets|scope, scope_id, period, unit, ceiling, reserved, spent|唯一 (scope, scope_id, period, unit)，非负约束|
|usage_ledger|bucket_id, attempt_id, event, amount, external_ref, dedupe_key|dedupe_key 唯一，预留、释放、结算、冲正采用追加记录|
|publication_keys|normalized_number, country, number, kind|规范公开号唯一，缺少种类代码的歧义数据先隔离|
|publication_evidence|publication_id, revision_id, source_record_id, payload_hash, field_refs_json, observed_at, retain_until|来源版本、记录标识、内容摘要联合唯一。受限内容不写入|
|dataset_memberships|dataset_id, publication_id, run_id, part_id|唯一 (dataset_id, publication_id, run_id, part_id)，发布时按文献去重|
|sync_commits|run_id, dataset_id, content_hash, version_id, stage|run_id 唯一，version_id 引用 dataset_versions，恢复时核对内容摘要|
|mcp_releases|package_id, version, digest, manifest_json, review_state, installed_path|唯一 (package_id, version, digest)，相同版本摘要变化须重新审核|
|admin_events|actor, action, target, result, trace_id, redacted_diff|索引 (target, created_at)，严禁明文密钥与未经许可的原文|

迁移顺序：暂停写入，使用 SQLite 一致性备份并记录数据集目录清单，验证恢复副本。事务内建表及索引，记录迁移版本。将原有 EPO 环境变量登记为引用，原始凭据不复制。保留历史 acquisitions 的只读详情和旧任务取消路径。重复迁移不产生重复实例。升级前后核对 datasets、dataset_versions 总数与内容哈希，并做外键检查。

### 3.4 预算与安全从首个请求生效

- 有效授权为全局、账号共享池、来源、计划和单次任务规则的交集。任务可收紧上限，不能突破上级限制。预留前执行短写事务，按固定顺序逐桶条件更新，任一不足则整笔回滚。网络请求在事务外执行。
- 可用额 = 上限 − 已结算 − 未释放预留。对每次调用按可证明上界预留，成功后结算并释放余量。跨日调用绑定原预留周期，按供应商账期对账。不跨币种直接加总。无法确定成本上限时，自动任务跳过该候选或进入待确认。
- 成本限制依赖供应商能执行的上界。无法保证上界的产品只开放人工授权模式，展示风险。超出预估的真实账单照实入账，冻结相关池并告警。网络超时且可能扣款时保留预留，使用请求标识查账，不能确认则禁止自动重放。
- 后端验证管理会话、请求来源与写操作防伪令牌，默认本机访问。管理员可改连接和授权，操作员只能在给定策略内运行，查看者只读脱敏结果。现有本地单用户部署先绑定本机所有者，未完成身份鉴别前禁止开放远程管理。
- 系统凭据库存密钥，服务身份须通过独立读取测试。前端只接收配置状态与末次轮换时间。日志过滤请求头、带密钥参数的 URL、响应正文与原始检索式。凭据轮换后失效旧连接，任务重新校验授权。
- 网络出口只允许获准目的地与协议。校验最终连接地址、DNS 解析和重定向，默认阻止回环、私网、链路本地和元数据地址。自建内网服务由部署人员在后端精确授权主机、端口和地址范围。限制响应体、解压量、超时和并发。参考 [OWASP SSRF 防护](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)。

## 4. P2 检索、详情与后端契约

### 4.1 首条可运行路径

先用固定响应跑通离线测试，再以获准的中国样本验证在线来源。建议优先试验 SerpApi 检索与详情、BigQuery 批量查询、智慧芽授权补全。若中国样本不达标则按 P0 报告调整优先级。EPO 保留原有操作，USPTO 先做产品清单与样本下载。每个未实测适配器在前端明确标记，不返回演示数据冒充成功。

用户选择中国、关键词“固态电池”、公开日期范围和希望补全的字段。服务将条件翻译为供应商语法，预览不支持的条件与估算费用。不得悄悄丢弃筛选条件。确认后分页拉取题录，用户勾选公开号，另行预览详情费用。批量补全只请求缺失字段，保留已确认内容和原始证据。

### 4.2 API 目录

以下均为拟新增接口，统一前缀 /api/v1。JSON 用 snake_case，ID 为不透明字符串。列表以 cursor、limit 分页，返回 items、next_cursor。GET 不触发外部付费调用。新建返回 201，异步操作返回 202 和 run_id 或 operation_id。写入携带 Idempotency-Key，重复键与不同请求体返回 409。编辑带 If-Match 版本，过期返回 412，提示刷新差异。

|方法与路径|请求关键字段|结果与约束|
|---|---|---|
|GET /source-templates、GET /sources|kind, region, operation, status|模板或实例列表，返回能力、授权、实测时间、共享上游、健康和用量|
|POST /sources、GET/PATCH/DELETE /sources/{id}|name, kind, template_id, config, mapping, policy_id|保存草稿或创建新版本。DELETE 执行归档，有活动引用时 409 并列出阻塞任务|
|PUT /sources/{id}/credential|secret 或部署侧授权的 secret_ref|仅写入，返回 configured、rotated_at，禁止响应回显|
|POST /sources/{id}/probe、POST /sources/{id}/preview-mapping|operation, revision, sample, max_cost|分开报告握手、认证、非空样本、字段映射与用量。默认用本地样本|
|POST /sources/{id}/actions|action=enable、disable、start、stop、restart、revert，目标 revision|检查操作权限、活跃任务和已测能力，停用立即停止新派发|
|POST /source-configs/export、POST /source-configs/import|ids 或 schema_version、bundle、dry_run、diff_hash|导出脱敏 JSON。先比较差异，再确认导入到禁用草稿|
|POST /previews|operation, query 或 publication_numbers, fields, policy_id, dataset_id|候选来源、条件损失、计费上界、有效期、预览标识|
|POST /runs、GET /runs、GET /runs/{id}|preview_id, confirmation_token 或查询过滤器|绑定用户、请求摘要、来源版本与预算。过期或条件变化返回 409|
|GET /runs/{id}/records、GET /runs/{id}/attempts|cursor, status, part_id|分页记录、字段证据、缺失原因或调用轨迹|
|POST /runs/{id}/actions|action=pause、resume、cancel、retry_failed、publish、reconcile，reason|仅允许合法状态迁移。核账需凭据和管理员权限|
|GET/POST /plans、GET/PATCH/DELETE /plans/{id}|query, mode, timezone, cron, dataset_id, policy_id, enabled|计划、下次触发、进度和覆盖缺口。删除计划不删数据集|
|POST /plans/{id}/run|window_start, window_end|按计划已有授权启动，超出授权则生成新预览|
|GET/POST /policies、PATCH /policies/{id}、POST /policies/simulate|rules, budgets, mock_event|版本化规则、冲突提示和无外部调用的路径演算|
|GET /usage、GET /audit-events|from, to, source_id, run_id, unit|分币种用量、预留、实付和脱敏操作记录|
|GET /mcp/catalog、POST /mcp/releases|package_id, version, digest, action=install、upgrade、rollback、remove|仅接受可信目录标识。返回异步操作编号|
|POST /sources/{id}/tools/discover、PUT /sources/{id}/tools/bindings|revision, tool_name, input_mapping, output_mapping, schema_hash|工具快照、绑定关系和变更差异|
|GET/PUT /scheduler、GET /operations/{id}|mode=embedded 或 service，期望版本|服务状态、运行身份、心跳、切换进度与失败原因|

### 4.3 请求与返回示例

示例为模拟输入，金额仅表示规则，未引用任何供应商报价。POST /api/v1/previews：

```json
{
  "operation": "search",
  "query": {"text":"固态电池","regions":["CN"],"date_field":"publication_date","from":"2025-01-01","to_exclusive":"2026-01-01"},
  "fields":["patent_number","title","abstract"],
  "policy_id":"policy_cn","dataset_id":"ds_01","limit":100
}
```

```json
{
  "preview_id":"pv_01","confirmation_token":"example-only",
  "expires_in_seconds":300,"candidates":[{"source_id":"src_01","rev":3}],
  "unsupported_filters":[],"cost_bound":{"unit":"CNY_fen","amount":0},
  "scope":"first_100","complete_set_promised":false
}
```

提交 POST /api/v1/runs，正文为 {"preview_id":"pv_01","confirmation_token":"example-only"}。返回 {"run_id":"r_01","state":"queued"}。令牌一次性使用，原请求幂等重放应返回已创建的任务。详情预览使用 operation=detail、publication_numbers 数组和 fields；批量预览使用 operation=bulk、query 与分片边界。计划授权固定范围、频率和最大用量，单次执行仍检查最新禁用列表和预算。

统一错误体示例：{"code":"budget_exceeded","message":"本月授权余额不足","retryable":false,"trace_id":"tr_01","next_action":"review_budget"}。401/403 区分未登录与无权操作，422 报字段路径，429 返回等待时间，502/504 表示同步上游异常。异步错误写入 attempts 与任务状态，前端不得把失败解析为空列表。

### 4.4 数据质量与发布

|业务字段|模型与冲突处理|
|---|---|
|公开号|复用 normalized_document_number，校验国家、文献号、种类代码。缺失时隔离，禁止只按申请号或标题去重。A 与 B 分开，同族只做关联|
|多语言与主体|title、abstract 缺值按模型保存空串并附缺失原因。localized_titles、localized_abstracts 保留原语种。区分申请人、受让人、权利人和发明人|
|权利要求与说明书|原始文本写 raw_claims，只有明确结构才写 claims。保留语言与截断标识。description、附图、PDF 分开验证，附件另存授权链接、摘要与到期时间|
|分类、引用与同族|IPC 与 CPC 分开，引用标明方向。family_id 带来源命名空间，跨库同族号不直接等同|
|法律状态|legal_events、legal_status_as_of 和辖区同时展示。缺少时点时显示“截至时间未知”，禁止从单条事件推断当前有效性|
|冲突与溯源|按字段优先级、语种、来源时点和完整程度选择值。空值不覆盖有效值。保留 FieldProvenance、FieldConflict、RecordProvenance 和选择原因，不以最后写入者覆盖|

只将通过校验的 publication 记录写入 canonical v4 JSONL，随后使用 engine/adapters/canonical.py 回读校验。application_evidence 走独立关联路径。人工限定前 100 条时明确标“选取的样本”，不得宣称全集。计划要求全集时，缺页、游标循环、总数不符、截断或解析失败都阻止完整发布。

## 5. P3 前端管理中心与 MCP

### 5.1 页面与动作

建议设置页新增“数据源管理”，数据集页保留“在线获取”入口。沿用现有 React、TypeScript 和 TanStack Query。主区域示意如下，数字与状态均为示例。

```text
数据源管理                              导入配置   新建数据源
来源列表 | 路由与预算 | MCP 目录 | 任务与订阅 | 用量与审计
地区 [中国]   操作 [检索]   类型 [全部]   状态 [全部]
来源           授权       实测         剩余额度     操作
自建库         已配置     检索通过      不计费       测试 编辑 停用
商业接口       凭据失效   上次失败      未知         更新凭据 轨迹
右侧详情       基本信息 / 能力与字段 / 费用 / 版本 / 日志
```

|页面|必须提供的操作|失败、空态与恢复|
|---|---|---|
|来源列表|按地区、能力、授权、健康筛选。新增、克隆、测试、编辑、停启、导入导出、归档|空态提供模板和文件入口。克隆不复制密钥。归档展示受影响计划，先改绑再提交|
|新建向导|选择类型 → 连接与认证 → 操作映射 → 预览样本 → 预算与授权 → 启用|随时保存草稿。禁用未通过的操作。测试有成本先提示上限。离开时提示未保存变更|
|路由与预算|按操作及地区排序，设置重试、触发原因、共享配额、日/月/单任务限额和通知阈值|展示策略演算。循环回退、币种不匹配或无候选时标出具体规则|
|MCP 目录|搜索已审核项目，查看版本、权限和数据接收方，安装、启停、更新、回滚、卸载|兼容性不足禁用操作并说明。查看安装日志和活动引用，支持重新验证工具|
|数据集在线获取|选择检索、按号补全、专题或批量，预览成本和分片，勾选结果并发布|区分无命中、来源不可用、部分结果和字段未授权。切换来源显示差异|
|任务与订阅|按计划、实例、状态筛选。立即执行、暂停、恢复、取消、补跑、重试失败分片、查询版本|任务详情按时间展示尝试、缺口、下次重试、实际费用和数据集链接。停计划与取消本次运行分开|
|用量与审计|查看已用、预留、未知费用和账单差异，管理员核对并备注，导出脱敏记录|不合并不同计量单位。超限或凭据失效进入站内待处理列表，可跳转修复|

前端使用来源 ID、版本、操作和筛选条件作为查询键。写入成功后刷新受影响的列表、详情和预算。只轮询活动任务，断开页面不取消后台执行。按钮有提交中状态，冲突保留本地输入并展示服务端差异。错误可键盘定位，状态用文字和图标共同表达。敏感输入不写浏览器持久缓存。

### 5.2 REST 配置与迁移

以下为自建服务模板示例，域名为占位符。保存时编译并检查映射。仅开放已定义的变量、路径选择和日期、数组转换，禁止任意脚本。请求模板不能改写已审核的主机。

```json
{
  "schema_version":1,"kind":"rest","base_url":"https://patents.example.org",
  "auth":{"type":"bearer","credential_slot":"patent_read"},
  "operation":"search","method":"GET","path":"/publications",
  "params":{"q":"{{query.text}}","cursor":"{{cursor}}"},
  "pagination":{"type":"cursor","next":"$.next"},
  "items":"$.items[*]",
  "mapping":{"patent_number":"$.pub","title":"$.name","abstract":"$.summary"}
}
```

针对 {"items":[{"pub":"CN1234567A","name":"示例"}],"next":null}，预览应显示 1 条、摘要缺失、无下一页。根路径失效报 mapping_invalid。缺少必需身份字段的行进入隔离统计。支持固定页码、偏移和游标三种分页，配置终止条件、最大页数、重复页检测与速率限制。

导出按白名单只含版本、模板、非敏感参数、映射、策略引用和凭据槽位，删除自定义头中的秘密值。导入先校验格式、网络范围、同名冲突与未知版本，再展示新增和覆盖差异。确认时比对差异摘要，保存为禁用草稿。导入不能触发安装、测试、外部请求或自动启用。

### 5.3 MCP 生命周期

按 [MCP 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 支持远程 Streamable HTTP 与本地 stdio。连接后 initialize、发送 initialized 通知、分页列出 tools/list。管理员按操作绑定工具与输入输出映射，调用 tools/call 时检查协商能力、isError、结果格式、超时与取消。工具描述及返回内容按不可信数据处理，禁止自动执行其建议命令。结构变化暂停相关绑定，保留旧快照供比较。

可信目录由部署方发布，后台校验受信公钥、清单签名、固定版本、制品摘要、撤销状态、平台架构及依赖锁。目录项还需列出权限、联网目的地、启动入口、许可证和维护人。Glama 页面不能直接转为可安装包。前端只提交目录标识和版本，禁止传任意 shell 命令。

安装在独立暂存目录完成。使用受限系统身份、明确的可写目录和网络许可，限制进程数、内存及执行时间。只注入本实例获准的凭据，不继承整个宿主环境。若缺少要求的隔离机制，拒绝启动并提示缺项。安装完成后先做无付费握手，再按授权验证样本。

升级采用并存版本。新版本通过工具差异检查与测试后切换新任务，旧任务继续使用原版本。失败时保持原活动版本；回滚同时恢复兼容的映射与配置。撤销版本立即禁止新调用，提示管理员迁移。卸载先检查任务和来源引用，仅清理目录登记的文件，保留数据集与审计记录。

## 6. P4 批量、专题和后台运行

### 6.1 两类计划

|场景|首次执行|后续执行|边界处理|
|---|---|---|---|
|每天跟踪中国固态电池专利|保存检索式、地区、目标集、时区、首次回填日、来源和预算版本|按上次成功水位回看可配置区间，优先取来源更新时间|只有公开日时定期回查历史。检索式变化新建版本并询问回填范围|
|补录 2025 年中国专利|按公开日将 [2025-01-01, 2026-01-01) 拆成按月分片|按缺口补跑，核对文件清单和变更批次|超过来源上限继续细分。最小时间粒度仍超限时换支持完整游标或批量文件的来源，禁止截断当完成|

计划使用明确时区，例如 Asia/Shanghai。按计划触发时间去重。停机漏跑的连续窗口可合并，不能跳过失败时间段。订阅重叠时保留各自任务归属，跨任务发布同一数据集时基于最新已提交版本重新合并。保留旧版本可追溯，禁止原地改写。

### 6.2 任务与分片状态

|状态|可执行操作|约束|
|---|---|---|
|awaiting_confirmation|确认、取消|预览过期后重新预览，未授权不派发|
|queued / running|暂停、取消、查看|原子领取，分片边界检查控制标记|
|paused / blocked|修改授权后恢复、终止|记录预算不足、认证失败、待核账或手动暂停等原因|
|partial / interrupted / failed|重试失败分片、新建修订任务|已验证的同版本分片可复用，不推进完整水位|
|publishing|查看|禁止取消。崩溃后先核对提交记录与目标目录|
|completed / cancelled|查看、复制为新任务|终态不覆盖，取消也保留已发请求的核账记录|

每页先写受许可的暂存文件，完成校验并原子改名，再在事务中登记摘要、计数和下一游标。事务失败的孤立文件按任务清单核验后重用或清理。检查点绑定来源版本、查询摘要、排序和快照，游标过期时只重跑对应分片。对不保证稳定排序的来源，记录复查窗口及不完整风险。

完成时逐片核对可用总量、末页信号、文件摘要与隔离记录，生成 manifest 和 canonical JSONL。发布前写入 sync_commits 意图，锁定目标数据集，核对基线版本，调用发布逻辑。成功后关联 dataset_versions、提交水位并更新任务。文件系统和数据库无法整体原子提交，重启时按 run_id、版本内容摘要和文件状态核对，已发布则补登记，未完成则恢复暂存，不重复发布。

### 6.3 两种运行模式

默认 embedded 随后端启动。可选 service 由操作系统服务管理器启动同一 worker 入口。建议先在现有 Windows 环境验证服务身份、路径、凭据读取和重启，再针对其他平台提供对应运行配置。前端只切换预定义服务，不执行任意系统命令。缺少服务权限时保留原模式并给出可操作的失败原因。

- 切换前检查数据库路径、数据目录、依赖、密钥与版本一致性。新执行者发出健康心跳后才接收新任务。旧任务在原执行者继续，停服务时先停止领取并完成当前分片。
- 使用短事务领取任务。建议心跳 15 秒、租约 90 秒，按压测调整。租约过期后递增 generation，所有写进度和发布动作校验 owner 与 generation。长调用独立续租；失去租约时停止新请求。
- 重启后先核对未结算费用和发布中的任务，再恢复缺失分片。工作台和独立服务同时运行只允许一次派发。暂停订阅不取消正在运行的任务。界面分别显示后台是否健康、最后心跳和下一次计划。
- 记录暂存体积、剩余磁盘和计划所需空间。低于配置的安全余量时停止下载并提示扩容。按授权期限清理缓存及关联索引，保留合规的最小审计信息。无法满足到期删除的内容不得进入长期不可变版本。

## 7. P5 自动切换、监控与验收

### 7.1 来源决策表

按操作、国家、留存许可、字段、已测能力和健康状态筛选，再按管理员顺序选择。每次切换必须重新检查实时授权及共享预算。一次执行维护已尝试来源和总调用上限，避免循环。

|事件|默认动作|前端证据|
|---|---|---|
|成功但零命中|按成功结束。仅在开启补充检索时继续|显示“0 条”，保留原条件与补充来源标签|
|部分字段缺失|仅在允许补全时调用有对应权限的详情接口|按字段展示来源、缺失原因和费用|
|401/403|暂停失效操作，跳过不可用来源，提示更新凭据|记录拒绝类别，避免重复认证|
|429 或共享额度耗尽|尊重 Retry-After，按策略延迟或换独立额度池|下一次重试时间、额度重置时间|
|超时或 5xx|只对可安全重试的请求执行带抖动的退避，达到阈值暂时停用该操作，再小流量探测|尝试次数、健康恢复时间、扣费是否确定|
|查询语义不兼容、结构改变|停止对应映射并提示修复，禁止自动放宽筛选|标出受影响的条件或字段差异|
|预算不足、未知价格|跳过不符合授权的候选，无可用来源则暂停|展示哪个上限生效，不显示虚假的零费用|
|批量中途切换|验证语义与完整性后重取完整受影响分片，不跨源续用游标|展示原来源、替代来源、丢弃的临时页和新范围|

示例：任务余额 10 元，两个并发请求各需预留 7 元。仅一笔成功，另一笔改用获准的免费源或等待。首笔实际结算 5 元并释放差额后余额为 5 元。重复收到同一结算事件，余额保持不变。以上为模拟值。

### 7.2 测试矩阵与上线标准

|编号|输入或故障|通过标准|
|---|---|---|
|T01|未配置任何密钥启动，执行原文件导入及 EPO 预览|旧数据集可读，原确认机制仍有效，未调用付费服务|
|T02|中国、海外样本，大小写与分隔符变体、A/B、同一申请多种公开|同一公开文献唯一，文种不混淆，来源证据可回查|
|T03|多来源中文空摘要、冲突标题、原始 claims、缺法律时点|不伪造字段结构或时效，显示冲突与缺失|
|T04|REST 路径变化、重复页、无下一页、未知认证|停止异常分页，正常末页通过，认证失败不报零命中|
|T05|导入含凭据、已启用标志、内部地址或未批准包的配置|拒绝危险项，草稿不自动运行，导出和日志无明文密钥|
|T06|远程 MCP 工具结构变化、本地包摘要错误、新版本启动超时|相关操作暂停，旧版仍可服务，回滚恢复匹配的配置|
|T07|预算并发竞争、重复结算、未知价格、调用后断电|无越权扣费请求，未知扣费只待核对，不重复自动提交|
|T08|429、5xx、成功零命中与同上游的两个包装器|按策略退避，同池不绕限，无故障时不误切换|
|T09|年度回填与专题命中同一条，缺一页后重跑|有两处归属，未完整时不发布，补齐后只有一次提交|
|T10|切换服务、电脑重启、租约过期、旧执行者晚返回|同一计划只派发一次，旧进程不能写入，水位连续|
|T11|发布前后分别断电、磁盘不足、用户在发布时取消|旧版本可读，无重复版本，恢复记录可核验|
|T12|操作员编辑密钥、查看者发起调用、浏览器重复提交|后端拒绝越权，幂等重放返回同一任务|
|T13|首次迁移、重复升级、恢复旧库并核对文件|旧数据哈希一致，配置可重建，无残留执行进程|

建议新增 tests/test_source_registry.py、test_source_budget.py、test_sync_recovery.py、test_mcp_catalog.py 及对应前端组件测试。CI 默认使用脱敏夹具、模拟时间和伪供应商。真实冒烟测试独立启用，要求明确账号、国家、调用次数、费用上界与清理计划。每个操作记录验证日期及缺口，离线测试不能代替实账验证。

开发完成后，从仓库根目录运行以下回归命令。前端命令需要已安装项目依赖与 Playwright 浏览器。本文未执行这些实现阶段测试。

```powershell
uv run pytest tests/test_acquisitions.py tests/test_dataset_publication.py
uv run pytest
npm --prefix frontend run test
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

### 7.3 发布、监控和回滚

1. 先交付只读来源列表、迁移和离线验证。通过单一中国来源的小流量样本后再开启真实写入。按来源及操作分别放开 REST、MCP、批量与自动切换，不能靠一次全局开启跳过各阶段门槛。
2. 监控成功率、零命中率、字段覆盖、数据延迟、异常切换率、预算预留时长、任务积压、最久心跳、磁盘用量和发布耗时。按实例与操作聚合，避免把检索式放入指标标签。超限、版本撤销、核账不明和连续同步失败生成站内告警。
3. 出现错误发布、未授权外发、预算失控或重复派发时先停相关调用和新任务，保留证据与未结算预留。核实进程停止后将读取指向上一可用数据集版本。配置与 MCP 包可独立回滚，撤销版本不得恢复。
4. 应用回退优先关闭新功能并保留新增表。确需恢复数据库时，先封存新写入及外部账单，恢复同一时间点的数据库与文件副本，核对迁移后新增数据和未决费用，确认无重复派发后再开启服务。

### 7.4 开发交付检查单

- [ ] P0 每个来源均有证据链接、可用操作、地区、授权条件、计费方式及实测状态。
- [ ] P1 迁移和恢复脚本、接口模型、凭据隔离及预算并发测试通过。
- [ ] P2 中国样本从检索到补全、发布、回读可追溯，旧导入和 EPO 工作流回归通过。
- [ ] P3 管理员能从页面完成三类接入、配置迁移和可信版本回退，所有敏感操作有审计。
- [ ] P4 两类同步、后台切换、重启恢复和断点续传通过故障演练。
- [ ] P5 测试矩阵、真实账号验证记录、监控说明、用户操作手册及回滚演练记录齐备。未验证的地区和能力保持可见但不可自动调用。
