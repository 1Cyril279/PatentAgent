import { useLayoutEffect, useRef } from "react";
import { ArrowUp, Database, FileText, RotateCcw, SlidersHorizontal, Square, Wrench } from "lucide-react";
import { useI18n } from "../../i18n";
import type { WorkbenchRoute } from "./AppShell";

interface ComposerProps {
  text: string;
  disabled: boolean;
  streaming: boolean;
  placeholder: string;
  dataVersion: string;
  mode: "detailed" | "concise";
  onToggleMode: () => void;
  onNavigate: (route: WorkbenchRoute) => void;
  onText: (text: string) => void;
  onStop: () => void;
  onSend: () => void;
  onRetry?: () => void;
}

export function Composer({ text, disabled, streaming, placeholder, dataVersion, mode,
  onToggleMode, onNavigate, onText, onStop, onSend, onRetry }: ComposerProps) {
  const { t, locale } = useI18n();
  const en = locale === "en-US";
  const field = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = field.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }, [text]);

  return <div className="shrink-0 px-3 pt-2 sm:px-6">
    <div className="mx-auto max-w-[1120px] rounded-2xl border border-zinc-300 bg-white px-3 py-2 shadow-[0_2px_10px_#18181b0a] focus-within:border-zinc-500">
      <textarea ref={field} value={text} onChange={event => onText(event.target.value)}
        onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            onSend();
          }
        }} placeholder={placeholder} aria-label={en ? "Analysis question" : "分析问题"}
        className="block max-h-[min(8rem,20dvh)] min-h-9 w-full resize-none bg-transparent px-1 py-1.5 text-sm text-zinc-800 outline-none placeholder:text-zinc-500"
        disabled={disabled} rows={1} />
      <div className="flex items-center gap-1 text-xs text-zinc-600">
        <button onClick={onToggleMode} className="view-mode">
          <SlidersHorizontal size={14} />{t("chat.responseMode", { mode: t(mode === "detailed" ? "chat.detailed" : "chat.concise") })}
        </button>
        <button onClick={() => onNavigate("capabilities")} className="icon-btn" aria-label={t("chat.viewAllCapabilities")} title={t("chat.viewAllCapabilities")}><Wrench size={15} /></button>
        <button onClick={() => onNavigate("reports")} className="icon-btn" aria-label={en ? "Open reports" : "打开报告"} title={t("chat.report")}><FileText size={15} /></button>
        {onRetry && !streaming && <button onClick={onRetry} className="icon-btn" aria-label={t("chat.retryLast")} title={t("chat.retryLast")}><RotateCcw size={15} /></button>}
        <button onClick={() => onNavigate("datasets")} title={dataVersion} aria-label={dataVersion}
          className="ml-auto flex min-w-0 items-center gap-1.5 rounded-md p-1.5 hover:bg-zinc-100">
          <Database size={14} className="shrink-0" /><span className="hidden truncate sm:block">{dataVersion}</span>
        </button>
        {streaming ?
          <button onClick={onStop} aria-label={en ? "Stop analysis" : "停止分析"} className="shrink-0 rounded-xl bg-rose-600 p-2 text-white"><Square size={16} className="fill-current" /></button> :
          <button onClick={onSend} aria-label={t("chat.send")} disabled={disabled || !text.trim()} className="shrink-0 rounded-xl bg-zinc-950 p-2 text-white hover:bg-zinc-700 disabled:cursor-not-allowed disabled:bg-zinc-600"><ArrowUp size={18} /></button>}
      </div>
    </div>
  </div>;
}
