import { useCallback, useEffect, useState } from "react";
import { Database, Plus, RefreshCw, X } from "lucide-react";
import "./sourceHub.css";

type Config = {
  project?: string;
  max_bytes?: number;
  tool_hash?: string;
  quota_pool?: string;
  name: string;
  kind: string;
  endpoint: string;
  credential: string;
  operation: string;
  method: string;
  tool: string;
  items: string;
  next_cursor: string;
  mapping: Record<string, string>;
  params: Record<string, string>;
  priority: number;
  retries: number;
  cost: number | null;
  daily: number;
  monthly: number;
  retain: boolean;
};
type Source = {
  id: string;
  rev: number;
  config: Config;
  enabled: number;
  verified: number;
  secured?: number;
  history?: number[];
};
type Run = {
  id: string;
  name: string;
  state: string;
  reason: string;
  ts: number;
  qty: number;
  spent: number;
  version: string;
  probe: boolean;
};
type Plan = { id: string; name: string; enabled: number; next_at: number };
type Dashboard = {
  sources: Source[];
  runs: Run[];
  plans: Plan[];
  catalog: { id: string; image: string; network: string }[];
  catalog_error: string;
  installed: { id: string; image: string }[];
  mode: { service: number; heartbeat: number };
  calls: {
    id: string;
    source: string;
    run: string;
    status: string;
    amount: number;
    ts: number;
  }[];
  events: { id: number; action: string; target: string; ts: number }[];
};
type Preview = {
  preview_id: string;
  job: typeof initial;
  probe: boolean;
  sources: Source[];
  parts: number;
};
type Results = {
  total: number;
  items: {
    patent_number: string;
    title: string;
    abstract: string;
    publication_date: string;
    description: string;
    raw_claims: { text: string }[];
  }[];
};
type Report = {
  total: number;
  latest: string;
  coverage: Record<string, number>;
  attempts: Dashboard["calls"];
};
const initial = {
  name: "专利检索",
  query: "固态电池",
  operation: "search",
  region: "CN",
  start: "",
  end: "",
  limit: 100,
  interval_hours: 0,
  budget: 0,
  sources: [] as string[],
  fallback: ["limit", "network", "server", "budget"],
};
const blank: Config = {
  name: "",
  kind: "rest",
  operation: "search",
  method: "GET",
  endpoint: "",
  credential: "",
  tool: "",
  items: "items",
  next_cursor: "next",
  priority: 10,
  retries: 0,
  cost: null,
  daily: 0,
  monthly: 0,
  retain: false,
  mapping: {
    patent_number: "pub",
    title: "name",
    abstract: "summary",
    publication_date: "publication_date",
  },
  params: {
    q: "query",
    country: "region",
    limit: "limit",
    cursor: "cursor",
    from: "start",
    to_exclusive: "end",
  },
};
const ops: Record<string, string> = {
  search: "检索",
  detail: "按号补全",
  bulk: "批量同步",
};
const kinds: Record<string, string> = {
  rest: "REST API",
  mcp: "远程 MCP",
  local_mcp: "本地 MCP",
  epo: "EPO OPS",
  serpapi: "SerpApi",
  bigquery: "Google BigQuery",
  patsnap: "智慧芽 D009",
  library: "本地库",
};
const states: Record<string, string> = {
  queued: "等待执行",
  running: "采集中",
  completed: "已完成",
  cancelled: "已取消",
  paused: "已暂停",
  partial: "结果不完整",
  blocked: "需处理",
  publishing: "发布中",
};
const errors: Record<string, string> = {
  auth: "来源停用、已变更或认证失败",
  limit: "请求被限流",
  budget: "预算不足",
  network: "连接失败",
  server: "上游异常",
  schema: "请核对响应字段、筛选条件与分页",
  more_results: "超出范围，请缩小查询或提高条数上限",
  cursor_loop: "上游游标异常",
  empty_probe: "未命中样本，请更换查询重试",
  reconcile: "请核对调用费用",
};
const stamp = (n: number) => new Date(n * 1000).toLocaleString();
const money = (n: number) => "¥" + (n / 100).toFixed(2);
async function api<T>(
  path: string,
  body?: unknown,
  method = body === undefined ? "GET" : "POST",
): Promise<T> {
  const res = await fetch("/api/v1/" + path, {
    method,
    headers: { "Content-Type": "application/json", "X-Patent-Hub": "1" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok)
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail),
    );
  return data;
}
function exportFile(s: Source) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob(
      [
        JSON.stringify(
          {
            schema_version: 1,
            config: { ...s.config, credential: "", retain: false },
          },
          null,
          2,
        ),
      ],
      { type: "application/json" },
    ),
  );
  link.download = "patent-source.json";
  link.click();
  URL.revokeObjectURL(link.href);
}

function ConsoleView({ changed }: { changed?: () => Promise<void> | void }) {
  const [tab, setTab] = useState("来源");
  const [data, setData] = useState<Dashboard>();
  const [job, setJob] = useState(initial);
  const [draft, setDraft] = useState<Source>();
  const [mapping, setMapping] = useState("");
  const [params, setParams] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("");
  const [probe, setProbe] = useState(false);
  const [detail, setDetail] = useState("");
  const [credential, setCredential] = useState<Source>();
  const [sample, setSample] = useState(
    '{"items":[{"pub":"CN1234567A","name":"示例"}],"next":null}',
  );
  const [sampleNumber, setSampleNumber] = useState("CN1234567A");
  const [tools, setTools] = useState<
    { name: string; hash: string; schema: unknown }[]
  >([]);
  const [results, setResults] = useState<{
    id: string;
    offset: number;
    data: Results;
  }>();
  const [report, setReport] = useState<Report>();
  function showRecords(id: string, offset = 0) {
    void act(async () => {
      const data = await api<Results>(
        "runs/" + id + "/records?offset=" + offset,
      );
      setReport(undefined);
      setResults({ id, offset, data });
    });
  }
  const refresh = useCallback(
    async () => setData(await api<Dashboard>("hub")),
    [],
  );
  useEffect(() => {
    const load = () => refresh().catch((e) => setMessage(e.message));
    void load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [refresh]);
  async function act(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      await fn();
      await refresh();
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function action(url: string, action: string, rev = 0) {
    void act(async () => {
      await api(url + "/actions", { action, rev });
      if (action === "publish") await changed?.();
    });
  }
  function edit(s?: Source) {
    const row = s ?? { id: "", rev: 0, enabled: 0, verified: 0, config: blank };
    setDraft(row);
    setParams(JSON.stringify(row.config.params, null, 2));
    setMapping(JSON.stringify(row.config.mapping, null, 2));
    setDetail("");
    setMessage("");
    setTools([]);
    setTab("来源");
  }
  function useSource(s: Source, test = false) {
    setProbe(test);
    setTab("在线获取");
    setPreview(undefined);
    setDetail("");
    setJob({
      ...initial,
      operation: s.config.operation,
      name: (test ? "验证 · " : "") + s.config.name,
      sources: [s.id],
      region: s.config.kind === "epo" ? "" : "CN",
      query:
        s.config.kind === "epo"
          ? 'ti="battery"'
          : s.config.operation === "search"
            ? "固态电池"
            : "",
    });
  }
  const cfg = draft?.config;
  function update(patch: Partial<Config>) {
    if (draft) setDraft({ ...draft, config: { ...draft.config, ...patch } });
  }
  function num(
    label: string,
    value: number | null,
    change: (v: number) => void,
  ) {
    return (
      <label>
        {label}
        <input
          type="number"
          min={0}
          value={value ?? ""}
          placeholder="未确认"
          onChange={(e) => change(Number(e.target.value))}
        />
      </label>
    );
  }
  function text(
    label: string,
    value: string,
    change: (v: string) => void,
    placeholder = "",
    type = "text",
  ) {
    return (
      <label>
        {label}
        <input
          type={type}
          value={value ?? ""}
          placeholder={placeholder}
          onChange={(e) => change(e.target.value)}
        />
      </label>
    );
  }
  const list = data?.sources ?? [];
  const names = (id: string) =>
    list.find((s) => s.id === id)?.config.name ?? id;
  return (
    <div className="source-hub">
      <nav>
        {["来源", "在线获取", "任务与订阅", "MCP 目录", "用量与审计"].map(
          (t) => (
            <button
              key={t}
              aria-pressed={tab === t}
              onClick={() => {
                setTab(t);
                setMessage("");
                setDetail("");
                setPreview(undefined);
                setProbe(false);
              }}
            >
              {t}
            </button>
          ),
        )}
        <button aria-label="刷新数据源" onClick={() => act(refresh)}>
          <RefreshCw size={14} />
        </button>
      </nav>
      {message && <p role="alert">{message}</p>}
      {busy && <p role="status">正在处理…</p>}
      <fieldset disabled={busy}>
        {tab === "来源" && !draft && (
          <>
            {credential && (
              <form
                className="hub-row"
                onSubmit={(e) => {
                  e.preventDefault();
                  const input = e.currentTarget.elements.namedItem(
                    "hubToken",
                  ) as HTMLInputElement;
                  const token = input.value;
                  input.value = "";
                  void act(async () => {
                    await api(
                      "sources/" + credential.id + "/credential",
                      { rev: credential.rev, token },
                      "PUT",
                    );
                    setCredential(undefined);
                  });
                }}
              >
                <label>
                  {credential.config.name} · Windows 加密保存后需重新验证
                  <input
                    required
                    type="password"
                    autoComplete="new-password"
                    name="hubToken"
                    placeholder="API Key / Access Token"
                  />
                </label>
                <button type="submit">保存密钥</button>
                <button type="button" onClick={() => setCredential(undefined)}>
                  关闭
                </button>
              </form>
            )}
            <div className="hub-row">
              <input
                placeholder="筛选名称、类型或能力"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
              <label className="hub-upload">
                导入配置
                <input
                  type="file"
                  hidden
                  accept=".json"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    e.target.value = "";
                    if (!f) return;
                    void act(async () => {
                      if (f.size > 64000) throw Error("配置过大");
                      const v = JSON.parse(await f.text());
                      if (
                        v.schema_version !== 1 ||
                        !v.config ||
                        !(v.config.kind in kinds) ||
                        v.config.kind === "library"
                      )
                        throw Error("配置格式错误");
                      edit({
                        id: "",
                        rev: 0,
                        enabled: 0,
                        verified: 0,
                        config: {
                          ...blank,
                          ...v.config,
                          credential: "",
                          retain: false,
                        },
                      });
                    });
                  }}
                />
              </label>
              <button className="primary" onClick={() => edit()}>
                <Plus size={14} />
                新建来源
              </button>
            </div>
            <small>
              本地库查询启动时载入的数据。外部来源保存后，先测试已知样本，再启用。
            </small>
            {list
              .filter((s) =>
                [s.config.name, kinds[s.config.kind], ops[s.config.operation]]
                  .join(" ")
                  .toLowerCase()
                  .includes(filter.toLowerCase()),
              )
              .map((s) => (
                <article key={s.id}>
                  <div>
                    <strong>{s.config.name}</strong>{" "}
                    <span className={s.enabled ? "ok" : ""}>
                      {s.enabled
                        ? "已启用"
                        : s.verified
                          ? "验证通过"
                          : "待验证"}
                    </span>
                    <small>
                      {kinds[s.config.kind]} · {ops[s.config.operation]} ·
                      优先级 {s.config.priority} ·{" "}
                      {s.config.cost === null
                        ? "费用未知"
                        : money(s.config.cost) + "/次"}{" "}
                      · v{s.rev}
                    </small>
                  </div>
                  <div className="hub-row">
                    {!!s.enabled && (
                      <button onClick={() => useSource(s)}>使用</button>
                    )}
                    {!["library", "epo"].includes(s.config.kind) && (
                      <button onClick={() => setCredential(s)}>
                        {s.secured ? "更新密钥" : "绑定密钥"}
                      </button>
                    )}
                    {s.config.kind !== "library" && (
                      <>
                        <button onClick={() => useSource(s, true)}>测试</button>
                        <button onClick={() => edit(s)}>编辑</button>
                        <button onClick={() => exportFile(s)}>导出</button>
                        {!!s.history?.length && (
                          <select
                            aria-label="回滚来源配置"
                            value=""
                            onChange={(e) => {
                              const v = e.target.value;
                              if (
                                v &&
                                confirm(
                                  "将历史配置恢复为新草稿，需重新绑定密钥并验证。",
                                )
                              )
                                void act(async () => {
                                  await api(
                                    "sources/" + s.id + "/rollback/" + v,
                                    { action: "rollback", rev: s.rev },
                                  );
                                });
                            }}
                          >
                            <option value="">回滚</option>
                            {s.history.map((v) => (
                              <option key={v} value={v}>
                                v{v}
                              </option>
                            ))}
                          </select>
                        )}
                        <button
                          onClick={() => {
                            if (confirm("归档该来源？历史任务仍会保留。"))
                              action("sources/" + s.id, "archive", s.rev);
                          }}
                        >
                          归档
                        </button>
                      </>
                    )}
                    <button
                      disabled={!s.verified}
                      onClick={() =>
                        action(
                          "sources/" + s.id,
                          s.enabled ? "disable" : "enable",
                          s.rev,
                        )
                      }
                    >
                      {s.enabled ? "停用" : "启用"}
                    </button>
                  </div>
                </article>
              ))}
          </>
        )}
        {tab === "来源" && cfg && draft && (
          <>
            <h3>{draft.id ? "编辑来源 · 保存将停用当前版本" : "新建来源"}</h3>
            <div className="hub-grid">
              {text("名称", cfg.name, (name) => update({ name }))}
              <label>
                接入方式
                <select
                  value={cfg.kind}
                  onChange={(e) =>
                    update({
                      kind: e.target.value,
                      endpoint: "",
                      credential: "",
                      tool: "",
                      operation:
                        e.target.value === "patsnap" ? "detail" : "search",
                      retain: false,
                      cost: null,
                    })
                  }
                >
                  {Object.entries(kinds)
                    .filter(([k]) => k !== "library")
                    .map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                操作
                <select
                  value={cfg.operation}
                  onChange={(e) => update({ operation: e.target.value })}
                >
                  {Object.entries(ops).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              {["rest", "mcp"].includes(cfg.kind) &&
                text(
                  "HTTPS 地址（禁止附带密钥）",
                  cfg.endpoint,
                  (endpoint) => update({ endpoint }),
                  "https://…",
                )}
              {cfg.kind === "local_mcp" && (
                <label>
                  已安装版本
                  <select
                    value={cfg.endpoint}
                    onChange={(e) => update({ endpoint: e.target.value })}
                  >
                    <option value="">选择版本</option>
                    {data?.installed.map((x) => (
                      <option key={x.id}>{x.id}</option>
                    ))}
                  </select>
                </label>
              )}
              {cfg.kind !== "epo" &&
                text(
                  "后端凭据代号（非密钥）",
                  cfg.credential,
                  (credential) => update({ credential }),
                  "如 PATENT_CN",
                )}
              {cfg.kind === "bigquery" && (
                <>
                  {text("Google Cloud 项目 ID", cfg.project || "", (project) =>
                    update({ project }),
                  )}
                  {num(
                    "单次扫描上限（字节）",
                    cfg.max_bytes ?? 0,
                    (max_bytes) => update({ max_bytes }),
                  )}
                </>
              )}
              {cfg.kind === "rest" && (
                <label>
                  请求方式
                  <select
                    value={cfg.method}
                    onChange={(e) => update({ method: e.target.value })}
                  >
                    <option>GET</option>
                    <option>POST</option>
                  </select>
                </label>
              )}
              {cfg.kind.includes("mcp") &&
                text("工具名称", cfg.tool, (tool) => update({ tool }))}
              {num("优先级（小值优先）", cfg.priority, (priority) =>
                update({ priority }),
              )}
              {text(
                "共享额度池（可选）",
                cfg.quota_pool || "",
                (quota_pool) => update({ quota_pool }),
                "如 team-cn",
              )}
              {num("重试次数（0–3）", cfg.retries, (retries) =>
                update({ retries }),
              )}
              <label>
                每次费用上界（分）
                <input
                  type="number"
                  min="0"
                  placeholder="未知时禁止调用"
                  value={cfg.cost ?? ""}
                  onChange={(e) =>
                    update({
                      cost:
                        e.target.value === "" ? null : Number(e.target.value),
                    })
                  }
                />
              </label>
              {num("每日上限（分）", cfg.daily, (daily) => update({ daily }))}
              {num("每月上限（分）", cfg.monthly, (monthly) =>
                update({ monthly }),
              )}
            </div>
            {cfg.kind.includes("mcp") && draft.id && (
              <>
                <button
                  onClick={() =>
                    act(async () =>
                      setTools(
                        await api<typeof tools>(
                          "sources/" + draft.id + "/tools",
                          {},
                        ),
                      ),
                    )
                  }
                >
                  发现已保存版本的工具
                </button>
                {tools.map((t) => (
                  <details key={t.name}>
                    <summary>{t.name}</summary>
                    <pre>{JSON.stringify(t.schema, null, 2)}</pre>
                    <button
                      onClick={() =>
                        update({ tool: t.name, tool_hash: t.hash })
                      }
                    >
                      绑定此工具及参数结构
                    </button>
                  </details>
                ))}
              </>
            )}
            {["rest", "local_mcp", "mcp"].includes(cfg.kind) && (
              <div className="hub-grid">
                {text("记录路径（根为 $）", cfg.items, (items) =>
                  update({ items }),
                )}
                {text("下一页游标路径", cfg.next_cursor, (next_cursor) =>
                  update({ next_cursor }),
                )}
                <label>
                  供应商参数 → 查询变量
                  <textarea
                    value={params}
                    onChange={(e) => setParams(e.target.value)}
                  />
                </label>
                <label>
                  标准字段 → 原始路径
                  <textarea
                    value={mapping}
                    onChange={(e) => setMapping(e.target.value)}
                  />
                </label>
              </div>
            )}
            {["rest", "local_mcp", "mcp"].includes(cfg.kind) && (
              <details>
                <summary>用本地 JSON 样本预览映射</summary>
                <textarea
                  className="w-full"
                  aria-label="样本响应"
                  value={sample}
                  onChange={(e) => setSample(e.target.value)}
                />
                {cfg.operation === "detail" &&
                  text("样本公开号", sampleNumber, setSampleNumber)}
                <button
                  onClick={() =>
                    act(async () =>
                      setDetail(
                        JSON.stringify(
                          await api("preview-mapping", {
                            config: {
                              ...cfg,
                              params: JSON.parse(params),
                              mapping: JSON.parse(mapping),
                            },
                            sample: JSON.parse(sample),
                            query: sampleNumber,
                          }),
                          null,
                          2,
                        ),
                      ),
                    )
                  }
                >
                  预览映射（不调用外部接口）
                </button>
              </details>
            )}
            <small>
              只填写已确认的费用上界。免费来源填
              0。密钥保存在服务端，禁止在名称、地址或映射中填写。
            </small>
            {!!draft.secured && (
              <small>
                为防止密钥发送到变更后的目标，保存新版本会解除当前密钥绑定。
              </small>
            )}
            <label className="hub-row">
              <input
                type="checkbox"
                checked={cfg.retain}
                onChange={(e) => update({ retain: e.target.checked })}
              />
              已确认允许向此来源发送查询并在本地留存结果
            </label>
            <button
              className="primary"
              onClick={() =>
                act(async () => {
                  await api("sources", {
                    id: draft.id,
                    rev: draft.rev,
                    config: {
                      ...cfg,
                      params: JSON.parse(params),
                      mapping: JSON.parse(mapping),
                    },
                  });
                  setDraft(undefined);
                  setDetail("");
                })
              }
            >
              保存草稿
            </button>{" "}
            <button
              onClick={() => {
                setDraft(undefined);
                setDetail("");
              }}
            >
              取消
            </button>
          </>
        )}
        {tab === "在线获取" && (
          <>
            <h3>{probe ? "测试来源 · 使用已知样本" : "创建采集任务"}</h3>
            {!preview ? (
              <>
                <div className="hub-grid">
                  {text("任务名称", job.name, (name) =>
                    setJob({ ...job, name }),
                  )}
                  <label>
                    操作
                    <select
                      disabled={probe}
                      value={job.operation}
                      onChange={(e) =>
                        setJob({
                          ...job,
                          operation: e.target.value,
                          sources: [],
                        })
                      }
                    >
                      {Object.entries(ops).map(([k, v]) => (
                        <option key={k} value={k}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>
                  {text(
                    job.operation === "detail" ? "公开号" : "检索式",
                    job.query,
                    (query) => setJob({ ...job, query }),
                  )}
                  {text("国家或组织代码（留空为全球）", job.region, (region) =>
                    setJob({ ...job, region: region.toUpperCase() }),
                  )}
                  {text(
                    "起始公开日",
                    job.start,
                    (start) => setJob({ ...job, start }),
                    "",
                    "date",
                  )}
                  {text(
                    "截止日（不含）",
                    job.end,
                    (end) => setJob({ ...job, end }),
                    "",
                    "date",
                  )}
                  {num("最多条数", job.limit, (limit) =>
                    setJob({ ...job, limit }),
                  )}
                  {num("每次任务预算（分）", job.budget, (budget) =>
                    setJob({ ...job, budget }),
                  )}
                  {!probe &&
                    num(
                      "订阅间隔（小时，0 为单次）",
                      job.interval_hours,
                      (interval_hours) => setJob({ ...job, interval_hours }),
                    )}
                </div>
                <h3>参与来源 · 按优先级切换</h3>
                <div className="hub-row">
                  {list
                    .filter(
                      (s) =>
                        s.config.operation === job.operation &&
                        (probe ? job.sources.includes(s.id) : s.enabled),
                    )
                    .map((s) => (
                      <label className="hub-row" key={s.id}>
                        <input
                          type="checkbox"
                          checked={job.sources.includes(s.id)}
                          disabled={probe}
                          onChange={(e) =>
                            setJob({
                              ...job,
                              sources: e.target.checked
                                ? [...job.sources, s.id]
                                : job.sources.filter((id) => id !== s.id),
                            })
                          }
                        />
                        {s.config.name}
                      </label>
                    ))}
                </div>
                {!probe && (
                  <>
                    <small>允许切换的原因</small>
                    <div className="hub-row">
                      {Object.entries({
                        limit: "限流",
                        auth: "认证",
                        network: "网络",
                        server: "服务异常",
                        budget: "预算不足",
                        schema: "映射错误",
                      }).map(([k, label]) => (
                        <label key={k} className="hub-row">
                          <input
                            type="checkbox"
                            checked={job.fallback.includes(k)}
                            onChange={(e) =>
                              setJob({
                                ...job,
                                fallback: e.target.checked
                                  ? [...job.fallback, k]
                                  : job.fallback.filter((x) => x !== k),
                              })
                            }
                          />
                          {label}
                        </label>
                      ))}
                    </div>
                  </>
                )}
                <button
                  className="primary"
                  disabled={!job.sources.length}
                  onClick={() =>
                    act(async () =>
                      setPreview(
                        await api<Preview>("previews?probe=" + probe, {
                          ...job,
                          start: job.start || null,
                          end: job.end || null,
                        }),
                      ),
                    )
                  }
                >
                  预览发送范围与费用
                </button>
              </>
            ) : (
              <>
                <p>
                  {job.query} · {job.region || "全球"} · {job.start} 至{" "}
                  {job.end} · {preview.parts} 个分片 · 最多 {job.limit} 条
                </p>
                {preview.sources.map((s) => (
                  <article key={s.id}>
                    <b>{s.config.name}</b>
                    {s.config.endpoint || kinds[s.config.kind]} ·{" "}
                    {money(s.config.cost ?? 0)}/次
                  </article>
                ))}
                <p>
                  每次任务上限 {money(job.budget)} ·{" "}
                  {job.interval_hours
                    ? "每 " + job.interval_hours + " 小时自动执行，直至暂停"
                    : "单次执行"}
                  。结果将保存在本地。
                </p>
                <button
                  className="primary"
                  onClick={() =>
                    act(async () => {
                      await api("runs", { preview_id: preview.preview_id });
                      setPreview(undefined);
                      setTab("任务与订阅");
                      setProbe(false);
                    })
                  }
                >
                  确认执行
                </button>{" "}
                <button onClick={() => setPreview(undefined)}>返回修改</button>
              </>
            )}
          </>
        )}
        {tab === "任务与订阅" && data && (
          <>
            {results && (
              <div className="hub-result">
                <div className="hub-row">
                  <b>
                    去重后共 {results.data.total} 条 · 第{" "}
                    {1 + results.offset / 20} 页
                  </b>
                  <button
                    disabled={!results.offset}
                    onClick={() => showRecords(results.id, results.offset - 20)}
                  >
                    上一页
                  </button>
                  <button
                    disabled={results.offset + 20 >= results.data.total}
                    onClick={() => showRecords(results.id, results.offset + 20)}
                  >
                    下一页
                  </button>
                  <button onClick={() => setResults(undefined)}>
                    关闭记录
                  </button>
                </div>
                {results.data.items.map((v) => (
                  <details key={v.patent_number}>
                    <summary>
                      {v.patent_number} · {v.title || "标题缺失"} ·{" "}
                      {v.publication_date || "日期未知"}
                    </summary>
                    <p>{v.abstract || "摘要缺失"}</p>
                    {v.description && (
                      <details>
                        <summary>说明书</summary>
                        <pre>{v.description}</pre>
                      </details>
                    )}
                    {!!v.raw_claims.length && (
                      <details>
                        <summary>权利要求原文</summary>
                        <pre>{v.raw_claims.map((c) => c.text).join("\n")}</pre>
                      </details>
                    )}
                    <details>
                      <summary>来源与全部字段</summary>
                      <pre>{JSON.stringify(v, null, 2)}</pre>
                    </details>
                  </details>
                ))}
              </div>
            )}
            {report && (
              <div className="hub-result">
                <div className="hub-row">
                  <b>
                    字段覆盖 · {report.total} 条 · 最新公开日{" "}
                    {report.latest || "未知"}
                  </b>
                  <button onClick={() => setReport(undefined)}>关闭报告</button>
                </div>
                <div className="hub-grid">
                  {Object.entries(report.coverage).map(([field, n]) => (
                    <label key={field}>
                      {field} · {n}/{report.total}
                      <progress value={n} max={report.total || 1} />
                    </label>
                  ))}
                </div>
                {report.attempts.map((a, i) => (
                  <small key={i}>
                    {stamp(a.ts)} · {names(a.source)} · {a.status} ·{" "}
                    {money(a.amount)}
                  </small>
                ))}
              </div>
            )}
            <article>
              <div>
                <b>{data.mode.service ? "独立后台进程" : "随工作台运行"}</b>
                <small>
                  {data.mode.service
                    ? "最近心跳 " + stamp(data.mode.heartbeat)
                    : "关闭后端暂停，重启后补跑"}
                </small>
              </div>
              <button
                onClick={() =>
                  act(async () => {
                    await api(
                      "scheduler?mode=" +
                        (data.mode.service ? "embedded" : "service"),
                      {},
                      "PUT",
                    );
                  })
                }
              >
                {data.mode.service ? "切回工作台" : "开启独立后台"}
              </button>
            </article>
            {data.plans.map((p) => (
              <article key={p.id}>
                <div>
                  {p.name}
                  <small>
                    订阅 · {p.enabled ? "下次 " + stamp(p.next_at) : "已暂停"}
                  </small>
                </div>
                <button
                  onClick={() =>
                    action("plans/" + p.id, p.enabled ? "pause" : "resume")
                  }
                >
                  {p.enabled ? "暂停订阅" : "恢复订阅"}
                </button>
              </article>
            ))}
            {!data.runs.length && <small>暂无采集任务，选择来源开始。</small>}
            {data.runs.map((r) => (
              <article key={r.id}>
                <div>
                  <strong>{r.name}</strong> · {states[r.state]} · {r.qty} 条 ·{" "}
                  {money(r.spent)}
                  <small>
                    {stamp(r.ts)} · {r.id.slice(0, 8)}{" "}
                    {errors[r.reason] || r.reason} {r.version}
                  </small>
                </div>
                <div className="hub-row">
                  {!!r.qty && (
                    <button onClick={() => showRecords(r.id)}>查看记录</button>
                  )}
                  <button
                    onClick={() =>
                      act(async () => {
                        setReport(
                          await api<Report>("runs/" + r.id + "/report"),
                        );
                        setResults(undefined);
                      })
                    }
                  >
                    覆盖与调用报告
                  </button>
                  {r.state === "completed" &&
                    !r.probe &&
                    !r.version &&
                    !!r.qty && (
                      <button
                        className="primary"
                        onClick={() => action("runs/" + r.id, "publish")}
                      >
                        发布数据集
                      </button>
                    )}
                  {["queued", "running"].includes(r.state) && (
                    <button onClick={() => action("runs/" + r.id, "pause")}>
                      暂停
                    </button>
                  )}
                  {["paused", "blocked"].includes(r.state) && (
                    <button onClick={() => action("runs/" + r.id, "resume")}>
                      恢复
                    </button>
                  )}
                  {[
                    "paused",
                    "blocked",
                    "queued",
                    "running",
                    "partial",
                  ].includes(r.state) && (
                    <button onClick={() => action("runs/" + r.id, "cancel")}>
                      取消
                    </button>
                  )}
                </div>
              </article>
            ))}
          </>
        )}
        {tab === "MCP 目录" && data && (
          <>
            <small>
              {data.catalog_error ||
                "只允许安装部署方审核的固定镜像。切换版本时另建来源并测试，保留旧来源以便回滚。"}
            </small>
            {!data.catalog.length && (
              <p>
                尚未配置可信目录。请检查 PATENTAGENT_MCP_CATALOG 及目录摘要。
              </p>
            )}
            {data.catalog.map((r) => (
              <article key={r.id}>
                <div>
                  <b>{r.id}</b> · 网络 {r.network}
                  <small>{r.image}</small>
                </div>
                {data.installed.some(
                  (i) => i.id === r.id && i.image === r.image,
                ) ? (
                  <button
                    onClick={() =>
                      edit({
                        id: "",
                        rev: 0,
                        enabled: 0,
                        verified: 0,
                        config: { ...blank, kind: "local_mcp", endpoint: r.id },
                      })
                    }
                  >
                    配置来源
                  </button>
                ) : (
                  <button
                    onClick={() =>
                      act(async () => {
                        await api("mcp/releases/" + r.id, {});
                      })
                    }
                  >
                    安装版本
                  </button>
                )}
              </article>
            ))}
          </>
        )}
        {tab === "用量与审计" && data && (
          <>
            <h3>最近 100 次调用 · 按配置上界计量</h3>
            {data.calls.map((c) => (
              <article key={c.id}>
                <div>
                  {names(c.source)} · {money(c.amount)} · {c.status}
                  <small>
                    {stamp(c.ts)} · 任务 {c.run.slice(0, 8)}
                  </small>
                </div>
                {["unknown", "reserved"].includes(c.status) && c.amount > 0 && (
                  <div>
                    {["charged", "released"].map((a) => (
                      <button
                        key={a}
                        onClick={() => {
                          if (confirm("已核对供应商账单？"))
                            action("calls/" + c.id, a);
                        }}
                      >
                        {a === "charged" ? "确认收费" : "释放预留"}
                      </button>
                    ))}
                  </div>
                )}
              </article>
            ))}
            <h3>操作日志</h3>
            {data.events.map((e) => (
              <small key={e.id}>
                {stamp(e.ts)} · {e.action} · {e.target}
              </small>
            ))}
          </>
        )}
        {detail && (
          <>
            <button onClick={() => setDetail("")}>关闭详情</button>
            <pre>{detail}</pre>
          </>
        )}
      </fieldset>
    </div>
  );
}

export function SourceHub({
  changed,
}: {
  changed?: () => Promise<void> | void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <button
        className="flex w-full items-center gap-3 text-left font-semibold text-slate-800"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Database size={19} className="text-blue-600" />
        专利数据源管理
        <span className="ml-auto text-sm font-medium text-blue-600">
          {open ? <X size={18} /> : "管理与采集 →"}
        </span>
      </button>
      {open && <ConsoleView changed={changed} />}
    </section>
  );
}
