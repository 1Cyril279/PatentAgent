# 数据源管理中心使用与部署

PatentAgent 4.0 面向本地单用户。打开「数据集」或「设置」，展开「专利数据源管理」。窄屏下可在「数据集」点「数据源」跳到该入口。要上传现有文件，请转到「本地导入」。EPO 两阶段表单单独运行。首次使用之前备份会话数据库和数据目录。新表均以 hub_ 开头，旧 acquisitions 表与新版队列独立。

## 十分钟验证

1. 在项目支持的 Python 3.11–3.13 环境安装锁定依赖。需要 MCP 时使用 `uv sync --frozen --extra mcp`。Windows 本机密钥绑定使用 pywin32 的 DPAPI，其他系统可用下方环境变量方式。
2. 工作台已加载数据时，选择「本机数据 · search」的「使用」。将地区改为数据所属国别，或留空查询所有国家。检索式填标题中的短语。这个来源只查询后端启动时载入的表，不会自动搜索所有历史数据集。
3. 点击「预览发送范围与费用」，检查参与来源、优先级、查询范围、任务预算和重复间隔。五分钟内确认，同一预览重复提交只创建一个任务。外部来源的测试也会发出真实请求，可能收费。
4. 在「任务与订阅」查看记录和覆盖报告。命中条数是采集计数，查看记录时按规范公开号去重。申请公开与授权公告分别保留。报告展示本次任务的非空字段数，不能据此推出供应商整体覆盖率。
5. 对完整的非测试任务点击「发布数据集」。发布会回读 canonical v4 JSONL 并创建不可变版本。订阅发布时合并同一计划此前成功记录。批量入库自动执行，转成供分析使用的版本需要手动发布。

下面是 4.0 的本机检索预览。启动时加载 [trend.jsonl](../samples/offline/trend.jsonl)，选择「本机数据 · search」，输入 `demonstration`，将默认地区 `CN` 改为 `US`，起止日期均留空。确认页会显示「日期不限」及本次任务使用的来源。下方的 EPO 表单独立于这次本机检索。

![在线获取确认页，参与来源仅有本机数据，最多 100 条，预算为零。](images/source-hub.png)

## 已实现与待验证

|来源|当前操作|认证、限制与验证|
|---|---|---|
|本地库|文本检索、按号、日期范围|无需凭据。地区使用 CN、US、EP、JP、KR、WO 等代码。测试用数据见 samples/offline/trend.jsonl|
|[EPO OPS](https://www.epo.org/en/searching-for-patents/data/web-services/ops)|题录检索|沿用 EPO_OPS_CONSUMER_KEY 和 EPO_OPS_CONSUMER_SECRET。只选 EPO，将地区清空，使用 CQL，最多 1,000 条|
|[SerpApi](https://serpapi.com/google-patents-api)|关键词与按公开号查询|API Key。每个操作单独建实例。未开放时间筛选和批量留存模板，搜索片段不能当作完整摘要|
|[智慧芽 D009](https://open.zhihuiya.com/devportal/api-reference/search/patent/query-search-patent-detail)|按号取详情|Bearer API Key。传 pn 和检索式，关闭同族替代。权利要求作为原文保存，实际字段取决于授权|
|[BigQuery](https://docs.cloud.google.com/bigquery/docs/reference/rest/v2/jobs/query)|标题/摘要文本、按号、分月回填|填写计费项目 ID、正数扫描上限与费用上界。凭据为有效的 OAuth Access Token。参数化 SQL，先 dryRun，然后带 maximumBytesBilled 执行。令牌过期需更新。长时间未完成的查询要在云控制台核账，不能假设未收费|
|自定义 REST|GET 查询参数或 POST JSON，单一详情、列表、游标|HTTPS 443，公开可解析的 IP，禁止重定向，Bearer 可选。暂不接受私网地址、任意认证脚本及自定义请求头|
|远程 MCP|Streamable HTTP 工具发现及只读操作映射|绑定工具名、参数和响应映射。保存工具结构摘要，结构变更阻断调用。只应使用经审核的只读工具|
|本地 MCP|受信 Docker 镜像版本、按需 stdio 容器|需 Docker、可选 MCP 包和自备的审核目录。按调用创建隔离容器，调用结束退出；启停来源控制后续调用|
|CNIPA、USPTO、Lens、WIPO|官方文件或经许可的通用接入|原有 USPTO XML、PFW JSON 与 Google JSONL 仍可用。没有提供通用 CNIPA 在线端点，未内置 ODP 自动下载与 WIPO SOAP/SFTP 等专用客户端|

外部供应商尚未实账验收。正式接入前以[开发方案 P0](patent-data-integration-development.md)的中国与海外对照集逐项核实地域、字段、日期、留存权和费用。部署方负责核实授权，严禁将未知收费填写为免费。未配置访问凭据时可进行本地映射预览。

## 配置示例

以自建 REST 为例，选择「新建来源」，填写真实 HTTPS 地址、操作、费用和权限。每个实例对应一种操作。填写的参数对象，键为上游参数名，值为查询变量。支持 query、region、limit、cursor、start、end。无对应参数时删除映射并清空相应筛选条件。end 不包含当天。

```json
{
  "params":{"q":"query","country":"region","limit":"limit","cursor":"cursor"},
  "items":"items",
  "next_cursor":"next",
  "mapping":{"patent_number":"pub","title":"name","abstract":"summary","publication_date":"date"}
}
```

在「用本地 JSON 样本预览映射」输入下方对象。应看到一条记录和缺失的摘要。路径支持点分对象属性，根用 $，游标结束须返回空值。没有可验证的分页终止信号时不要将该来源用于全量采集。

```json
{"items":[{"pub":"CN1234567A","name":"样例","date":"20250102"}],"next":null}
```

选择「保存草稿」，绑定凭据，点击「测试」，用一个已知的正样本预览并确认。验证通过后手动启用。启用测试只验证本次响应和身份映射，不保证分页完整性。编辑或回滚配置会生成新草稿、清除本机密钥并解除验证。原计划固定旧版本，变更后应暂停旧计划，重新预览并创建新计划。

### 密钥

Windows 可从来源行「绑定密钥」输入，DPAPI 绑定当前用户身份，浏览器不保存。使用环境变量时，若凭据代号为 PATENT_CN，服务端读取 PATENT_SOURCE_PATENT_CN_TOKEN 及 PATENT_SOURCE_PATENT_CN_TARGET。目标必须与 REST 或 MCP 的完整 URL、本地目录项目 ID、serpapi、patsnap 或 bigquery:项目ID 完全匹配。切换运行模式时应确保后台进程使用同一系统账号和环境。

禁止在 URL、映射、名称和测试样本中写密钥。导出 JSON 会移除凭据代号及留存授权，不导出 DPAPI 密文。导入只在前端生成待审草稿，需重新授权。查询、游标、任务响应与样本记录会持久化到本机会话库，需妥善控制文件权限与备份。当前未实现按供应商许可自动到期清除，不适用于不允许本地长期留存的来源。

### 本地 MCP 安装和版本切换

部署方在工作台受管目录外提供可信 JSON 数组，并设置 PATENTAGENT_MCP_CATALOG 指向该文件。每项包含 id、image、network、revoked。image 采用仓库名加 @sha256 和 64 位制品摘要，版本 ID 必须唯一。network 默认 none；需要出站访问时只能使用部署方预建并限制出站的专用 Docker 网络。容器须兼容非 root、只读根文件系统和 stdio，凭据变量为 PATENT_API_KEY。

优先配置 PATENTAGENT_MCP_CATALOG_PUBLIC_KEY，为 Base64 编码的 Ed25519 原始公钥。使用目录发布方交付的同名 .sig 二进制分离签名，需要 cryptography。无公钥时要求部署方通过 PATENTAGENT_MCP_CATALOG_SHA256 固定本机目录的完整文件摘要。没有可信锚时不开放安装。仓库不附带预审第三方镜像，也不会执行 Glama 页面中的安装命令。

在「MCP 目录」安装指定版本并新建来源。先保存，编辑时发现工具并绑定结构，核对参数和返回字段，保存后重新绑定所需凭据。升级时并行安装新版本，另建来源验证后切换计划，旧任务可继续使用原实例。配置回滚不会恢复密钥。撤销版本必须同步更新可信目录和签名。Docker 镜像回收由部署方管理。

## 调度、费用和故障处理

- 时间范围按月分片，最多十年、单任务最多 10,000 条，单页最多 100 条。每页落库并保存游标。超上限时标注 partial，拆小范围重建任务。切换来源时从头获取任务，避免混用游标。空结果正常结束，不自动切换。
- 订阅以整小时间隔运行。重启后将漏跑合并为一次。支持日期筛选的开放区间专题通常从上次成功任务的发起日回看三天，其他查询重复执行原范围。原计划卡住时先处理未完成任务。暂停订阅只影响后续触发。
- 独立后台为本机子进程，不注册系统服务。关机期间不运行。重开工作台后，若心跳超过 150 秒未更新，会回退到内置模式。在使用操作系统自动重启前先核实用户、数据库、数据路径和受信目录。不要在两个不同主机上共享此 SQLite 文件。
- 以人民币分配置每次请求费用上界、任务预算、UTC 日和月上限。额度池由共享代号、凭据代号、地址或来源类型依次确定。同一商业账号的多个入口请显式设置相同额度池和限额。每次供应商操作按填写的上界计量，账面用量并非供应商实付账单。用户配置的上界若低于实际收费，应用无法保证真实费用不超标。
- 供应商调用失败且可能收费时保留预留，在「用量与审计」核对账单后确认收费或释放，再恢复任务。免费调用可按规则重试或切换。规则和额度在发起任务时固定，停用来源后不再分派。
- 事故回退先暂停订阅和新调用，切回工作台，核对未决费用，保留会话库、数据目录和版本摘要。旧 EPO 与文件入口可继续使用。发布中断后需核对已生成的数据集版本，不应直接清除历史状态。

## 实际接口和验证

实际前缀 /api/v1，需本机访问、可信 Origin 和 X-Patent-Hub 请求头值 1。GET /hub 汇总来源、计划、最近 100 个任务和调用。POST /sources 新建或带 id、rev 修改，PUT /sources/{id}/credential 更新密钥。POST /preview-mapping 用样本验证，POST /previews 创建确认预览，POST /runs 用 preview_id 提交。GET /runs/{id}/records 与 /report 查看结果。任务、计划和来源的动作使用 POST /对应资源/{id}/actions。PUT /scheduler?mode=service 或 embedded 切换。详细参数见 [FastAPI 路由](../patent_agent/api/routes/source_hub.py)。

测试入口为 tests/test_source_hub.py、frontend/src/features/dataSources/SourceHub.test.tsx 和 frontend/e2e/source-hub.browser.ts。浏览器验收须使用隔离数据库、单独的空数据目录及仅含 samples/offline/trend.jsonl 的启动目录。设置 PATENTAGENT_E2E_URL、PATENTAGENT_HUB_FIXTURE=1 后在 frontend 执行 npm run test:e2e -- source-hub.browser.ts。测试会发布样本并切换后台模式，不能指向生产实例。
