import { useState } from "react";
import {
  ArrowUpRight, Columns3, Files, Folders, Layers3, List, ScanSearch, Waypoints, Wrench,
  type LucideIcon,
} from "lucide-react";
import { useI18n } from "../../i18n";
import type { CapabilityDefinition, DataSummary, Tool } from "../../types";
import { CapabilityCards } from "../capabilities/CapabilityCards";

interface OverviewProps {
  summary: DataSummary | null;
  tools?: Tool[];
  capabilities: CapabilityDefinition[];
  onPrompt: (prompt: string) => void;
  onManage: () => void;
  onTools: () => void;
}

// A repeated radial dot motif, purely ornamental. The API exposes no time series here.
function DotTrim() {
  return <span className="dot-trim" aria-hidden="true" />;
}

function Metric({ icon: Icon, label, value, caption, tone }: {
  icon: LucideIcon;
  label: string;
  value?: number;
  caption: string;
  tone: string;
}) {
  const { locale } = useI18n();
  return <div className={`metric ${tone}`}>
    <dt className="flex items-center gap-1.5 text-xs text-zinc-600 sm:text-sm">
      <Icon className="shrink-0" size={16} strokeWidth={2.3} />{label}
    </dt>
    <dd className="mt-3">
      <strong className="block text-[clamp(1.25rem,3vw,2.125rem)] font-semibold leading-tight tracking-tight text-zinc-950">
        {value?.toLocaleString(locale) ?? "—"}
      </strong>
      <span className="block truncate text-xs text-zinc-600" title={caption}>{caption}</span>
    </dd>
    <DotTrim />
  </div>;
}

export function Overview({ summary, tools, capabilities, onPrompt, onManage, onTools }: OverviewProps) {
  const { locale } = useI18n();
  const [board, setBoard] = useState(true);
  const en = locale === "en-US";
  const sections = summary?.ipc_sections;
  const groups = [
    { icon: ScanSearch, name: en ? "Search & monitoring" : "检索与监测", ids: ["patent_search", "search_monitor", "legal_claims"] },
    { icon: Waypoints, name: en ? "Technology" : "技术分析", ids: ["technology_landscape", "technology_topics", "technology_roadmap"] },
    { icon: Folders, name: en ? "Competitive intelligence" : "竞争与价值", ids: ["competition", "value_opportunity", "citation_family"] },
  ];
  const unknown = capabilities.filter(item => !groups.some(group => group.ids.includes(item.id)));
  if (unknown.length) groups.push({ icon: Layers3, name: en ? "More" : "其他能力", ids: unknown.map(item => item.id) });

  return <div>
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="page-title">{en ? "Analysis overview" : "专利分析概览"}</h1>
        <p className="mt-1 text-[13px] text-zinc-600">
          {summary ? (en ? "Choose a question to edit, or write your own below." : "选择示例问题填入输入框，或直接输入分析需求。")
            : (en ? "Import a dataset or bind an existing one to this session." : "导入专利数据，或为当前会话绑定已有数据集。")}
        </p>
      </div>
      {!summary && <button className="primary-button" onClick={onManage}>
        {en ? "Manage datasets" : "前往数据集"}<ArrowUpRight size={14} />
      </button>}
    </div>
    <dl className="metrics">
      <Metric icon={Files} tone="text-orange-600" label={en ? "Patents" : "专利总量"} value={summary?.total_patents}
        caption={summary?.year_range[0] && summary.year_range[1] ? summary.year_range.join(" – ") : (en ? "Current dataset" : "当前数据集")} />
      <Metric icon={Layers3} tone="text-blue-600" label={en ? "IPC sections" : "IPC 部类"} value={sections?.length}
        caption={sections?.join(" · ") || (en ? "Classification" : "技术分类")} />
      <Metric icon={Wrench} tone="text-emerald-600" label={en ? "Ready tools" : "可用工具"}
        value={summary ? tools?.filter(tool => tool.availability?.available !== false).length : undefined}
        caption={tools ? (en ? `Of ${tools.length} tools` : `共 ${tools.length} 个工具`) : (en ? "Quick tools" : "快捷工具")} />
    </dl>
    <section>
      <div className="my-4 flex flex-wrap items-center gap-1 border-y border-zinc-200/80 py-2">
        <h2 className="mr-2 border-r border-zinc-200 pr-3 text-[15px] font-semibold">{en ? "Capabilities" : "分析能力"}</h2>
        <button className="view-mode" aria-pressed={board} onClick={() => setBoard(true)}>
          <Columns3 size={15} />{en ? "Board" : "看板"}
        </button>
        <button className="view-mode" aria-pressed={!board} onClick={() => setBoard(false)}>
          <List size={15} />{en ? "List" : "列表"}
        </button>
        <button className="view-mode ml-auto" onClick={onTools}>
          {en ? "All tools" : "全部工具"}<ArrowUpRight size={15} />
        </button>
      </div>
      {capabilities.length === 0 ?
        <p className="rounded-xl border border-dashed border-zinc-200 p-6 text-center text-sm text-zinc-500">
          {en ? "No capabilities available for this session." : "当前会话暂无可展示的分析能力。"}
        </p> : board ?
        <div className="grid gap-3 md:grid-cols-3">
          {groups.map(({ name, ids, icon: Icon }) => {
            const items = capabilities.filter(item => ids.includes(item.id));
            if (!items.length) return null;
            return <section key={name} className="min-w-0 rounded-[14px] bg-zinc-100/90 p-1.5">
              <h3 className="flex items-center gap-2 px-2 pb-2 pt-1 text-[13px] font-semibold">
                <Icon size={16} className="text-zinc-500" />{name}
                <span className="rounded border border-black/[.08] bg-white px-1.5 text-[11px] font-normal text-zinc-600 shadow-sm">{items.length}</span>
              </h3>
              <CapabilityCards capabilities={items} onPrompt={onPrompt} compact />
            </section>;
          })}
        </div> :
        <CapabilityCards capabilities={capabilities} onPrompt={onPrompt} compact list />}
    </section>
  </div>;
}
