import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ChevronDown, ChevronRight, ChevronsLeft, ChevronsRight, Database, FileText,
  FolderClosed, Github, Home, Menu, Settings, Wrench, X,
} from "lucide-react";
import { useI18n } from "../../i18n";
import "./workbench.css";

export type WorkbenchRoute = "chat" | "datasets" | "capabilities" | "reports" | "settings";

interface AppShellProps {
  route: WorkbenchRoute;
  onNavigate: (route: WorkbenchRoute) => void;
  backendOnline: boolean | null;
  datasetLabel: string;
  llmLabel: string;
  taskRunning: boolean;
  error?: string | null;
  onDismissError?: () => void;
  context?: ReactNode;
  children: ReactNode;
}

const routes = {
  chat: { icon: Home, tone: "" },
  datasets: { icon: Database, tone: "bg-zinc-800" },
  capabilities: { icon: Wrench, tone: "bg-blue-600" },
  reports: { icon: FileText, tone: "bg-orange-600" },
  settings: { icon: Settings, tone: "bg-emerald-700" },
};

function Brand() {
  return <div className="flex items-center gap-2 text-lg font-semibold tracking-tight">
    <svg width="21" height="21" viewBox="0 0 28 28" aria-hidden="true">
      {Array.from({ length: 14 }, (_, i) => (
        <path key={i} d="M13 1h2.4l-.5 8H13.5Z" transform={`rotate(${i * 360 / 14} 14 14)`} />
      ))}
    </svg>
    PatentAgent
  </div>;
}

export function AppShell({
  route, onNavigate, backendOnline, datasetLabel, llmLabel, taskRunning,
  error, onDismissError, context, children,
}: AppShellProps) {
  const [showContext, setShowContext] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [resources, setResources] = useState(true);
  const { locale, setLocale, t } = useI18n();
  const opener = useRef<HTMLButtonElement>(null);
  const drawer = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!showContext) return;
    const dialog = drawer.current;
    dialog?.showModal?.();
    const desktop = window.matchMedia?.("(min-width: 1024px)");
    const close = () => { if (desktop?.matches) setShowContext(false); };
    desktop?.addEventListener("change", close);
    return () => {
      desktop?.removeEventListener("change", close);
      dialog?.close?.();
      opener.current?.focus();
    };
  }, [showContext]);
  useEffect(() => setShowContext(false), [route]);

  const compact = collapsed && !showContext;
  const en = locale === "en-US";
  const Current = routes[route].icon;
  const toggleName = compact ? (en ? "Expand sidebar" : "展开侧栏") : (en ? "Collapse sidebar" : "收起侧栏");
  const backendStatus = backendOnline === null ? (en ? "Connecting…" : "连接中…")
    : t(backendOnline ? "status.backendOnline" : "status.backendError");

  function navItem(id: WorkbenchRoute) {
    const { icon: Icon, tone } = routes[id];
    const label = t(`nav.${id}`);
    return (
      <button key={id} type="button" onClick={() => { setShowContext(false); onNavigate(id); }}
        className="workspace-link" aria-current={route === id ? "page" : undefined} aria-label={label} title={label}>
        {tone ? <span className={`nav-tile ${tone}`}><Icon size={14} /></span> : <Icon size={18} />}
        {!compact && label}
      </button>
    );
  }

  const sidebar = (
    <nav className={`workspace-nav ${compact ? "is-compact" : ""}`} aria-label={t("app.title")}>
      <div className="flex h-[54px] shrink-0 items-center justify-between">
        {!compact && <Brand />}
        {showContext ?
          <button onClick={() => setShowContext(false)} aria-label={t("status.closeContext")} className="icon-btn"><X size={18} /></button> :
          <button className="sidebar-toggle" aria-expanded={!compact} aria-label={toggleName} title={toggleName}
            onClick={() => setCollapsed(!collapsed)}>
            {compact ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}
          </button>}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto pb-4">
        {navItem("chat")}
        {!compact && context}
        {!compact && <button className="nav-group-title" aria-expanded={resources} onClick={() => setResources(!resources)}>
          {en ? "Workspace" : "工作区"}<ChevronDown size={14} />
        </button>}
        {(resources || compact) && (["datasets", "capabilities", "reports", "settings"] as const).map(navItem)}
      </div>
      <div className="border-t border-black/[.07] py-2">
        <a className="workspace-link" aria-label={t("footer.githubRepo")} title={t("footer.githubRepo")}
          href="https://github.com/iStoryOfSpring/PatentAgent" target="_blank" rel="noopener noreferrer">
          <Github size={17} />{!compact && t("footer.githubRepo")}
        </a>
        <div title={backendStatus} className="flex h-8 items-center gap-2 px-2 text-xs text-zinc-600">
          <span className={`mx-1.5 h-2 w-2 shrink-0 rounded-full ${backendOnline ? "bg-emerald-500" : backendOnline === false ? "bg-rose-500" : "bg-amber-400"}`} />
          <span className={compact ? "sr-only" : ""}>{backendStatus}</span>
        </div>
      </div>
    </nav>
  );

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-white text-zinc-950">
      {!showContext && <div className="hidden shrink-0 lg:block">{sidebar}</div>}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[54px] shrink-0 items-center gap-3 border-b border-zinc-200/80 px-3 md:px-6">
          <button ref={opener} onClick={() => setShowContext(true)} className="shrink-0 rounded-md p-2 hover:bg-zinc-100 lg:hidden"
            aria-label={t("status.openContext")}><Menu size={18} /></button>
          <div className="flex min-w-0 flex-1 items-center gap-2 text-sm">
            <span className="hidden items-center gap-2 text-zinc-500 sm:flex">
              <FolderClosed size={16} />{en ? "Workspace" : "工作台"}<ChevronRight size={14} />
            </span>
            <Current size={16} className="shrink-0 text-zinc-500" />
            <span className="truncate font-medium">{t(`nav.${route}`)}</span>
          </div>
          <div className="hidden max-w-[48%] items-center gap-4 text-xs text-zinc-600 md:flex">
            <StatusDot ok={Boolean(datasetLabel)} label={datasetLabel || t("status.datasetNotLoaded")} />
            <StatusDot ok={Boolean(llmLabel)} label={llmLabel || t("status.llmNotConnected")} />
          </div>
          {taskRunning && <span className="text-xs text-emerald-700">{t("status.analysisRunning")}</span>}
          <select id="locale-select" aria-label={t("language.label")} value={locale}
            onChange={event => setLocale(event.target.value as typeof locale)}
            className="h-8 max-w-[6.5rem] shrink-0 rounded-lg border border-zinc-200 bg-white px-2 text-xs text-zinc-700">
            <option value="zh-CN">{t("language.zh")}</option>
            <option value="en-US">{t("language.en")}</option>
          </select>
        </header>
        {error && <div role="alert" className="flex max-h-[25dvh] justify-between gap-3 overflow-auto border-b border-rose-200 bg-rose-50 px-5 py-2 text-sm text-rose-700">
          <span className="min-w-0 break-words">{error}</span>
          <button onClick={onDismissError} aria-label={t("errors.dismiss")} className="shrink-0 self-start"><X size={16} /></button>
        </div>}
        <main className="flex min-h-0 flex-1 flex-col overflow-hidden [&>*]:min-h-0 [&>[role=status]]:shrink-0">{children}</main>
        <footer className="shrink-0 px-3 py-1.5 text-center text-[11px] text-zinc-500">{t("app.subtitle")}</footer>
      </div>
      {showContext && <dialog ref={drawer} onCancel={() => setShowContext(false)}
        onClick={e => { if ((e.target as HTMLElement).closest("[data-session]")) setShowContext(false); }}
        className="fixed inset-0 m-0 flex h-dvh max-h-none w-screen max-w-none bg-transparent p-0 backdrop:bg-black/30"
        aria-modal="true" aria-label={t("app.title")}>
        {sidebar}
        <button className="flex-1" aria-label={t("status.contextOverlay")} onClick={() => setShowContext(false)} />
      </dialog>}
    </div>
  );
}

function StatusDot({ ok, label }: { ok: boolean; label: string }) {
  return <span title={label} className="max-w-52 truncate">
    <span className={`mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle ${ok ? "bg-emerald-500" : "bg-zinc-300"}`} />
    {label}
  </span>;
}
