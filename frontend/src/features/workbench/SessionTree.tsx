import { useState } from "react";
import { ChevronDown, MessageSquare, Pencil, Plus, Trash2 } from "lucide-react";
import { useI18n } from "../../i18n";
import type { DataSummary, SessionSummary } from "../../types";

interface SessionTreeProps {
  sessions: SessionSummary[];
  activeId: string;
  busy: boolean;
  summary: DataSummary | null;
  dataset?: string;
  fullName?: string;
  onNew: () => void;
  onSelect: (id: string) => void;
  onRename: (session: SessionSummary) => void;
  onDelete: (session: SessionSummary) => void;
  onManage: () => void;
}

export function SessionTree({ sessions, activeId, busy, summary, dataset, fullName, onNew, onSelect, onRename, onDelete, onManage }: SessionTreeProps) {
  const [open, setOpen] = useState(true);
  const { t, locale } = useI18n();
  return <>
    <button className="nav-group-title" aria-expanded={open} onClick={() => setOpen(!open)}>
      {t("chat.session")}<ChevronDown size={14} />
    </button>
    <button data-session className="workspace-link" disabled={busy} onClick={onNew}>
      <Plus size={18} />{t("session.new")}
    </button>
    {open && <ul className="max-h-[32dvh] overflow-y-auto">
      {sessions.map(session => {
        const count = session.turn_count || 0;
        const description = [session.name, t("session.turns", { count }), t(session.dataset_version_id ? "session.bound" : "session.unbound")].join(" · ");
        return <li key={session.id} className="session-branch group">
          <div className="flex min-w-0 flex-1 items-center rounded-lg hover:bg-black/[.04] focus-within:bg-black/[.04]">
            <button data-session className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-lg px-1.5 text-[13px] text-zinc-600 aria-[current=true]:font-semibold aria-[current=true]:text-black"
              aria-current={activeId === session.id ? "true" : undefined} title={description} aria-label={description}
              disabled={busy} onClick={() => onSelect(session.id)}>
              <MessageSquare size={15} className="shrink-0 text-zinc-500" />
              <span className="truncate">{session.name}</span>
              <span className="ml-auto text-xs font-normal tabular-nums text-zinc-500">{count}</span>
            </button>
            <button disabled={busy} onClick={() => onRename(session)} className="session-action icon-btn" aria-label={(locale === "en-US" ? "Rename session " : "重命名会话 ") + session.name}><Pencil size={13} /></button>
            <button disabled={busy} onClick={() => onDelete(session)} className="session-action icon-btn hover:text-rose-600" aria-label={t("tool.delete") + " " + session.name}><Trash2 size={13} /></button>
          </div>
        </li>;
      })}
    </ul>}
    <button className="mt-3 w-full rounded-lg border border-black/[.08] bg-white/60 px-3 py-2 text-left hover:bg-white" onClick={onManage} title={fullName}>
      <span className="block truncate text-[13px] font-medium">{dataset || t("chat.defaultDataset")}</span>
      <span className="block text-xs text-zinc-500">{summary?.year_range[0] && summary.year_range[1] ? t("chat.dataSummary", {
        count: summary.total_patents.toLocaleString(locale), start: summary.year_range[0], end: summary.year_range[1],
      }) : summary ? t("chat.patentCount", { count: summary.total_patents.toLocaleString(locale) }) : t("chat.dataNotLoaded")}</span>
      <span className="mt-2 block text-xs text-zinc-700">{t("chat.manageDatasets")} →</span>
    </button>
  </>;
}
