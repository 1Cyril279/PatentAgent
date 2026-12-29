import { useEffect, useRef, useState } from "react";
import { Download, FileText, Loader2, Plus } from "lucide-react";
import { createReport, fetchReports, fetchReportTurns, reportUrl, type ReportTurn } from "../../api";
import type { ReportSummary } from "../../types";
import { useI18n } from "../../i18n";

export function ReportsPage({ sessionName, activeSessionId, onError }: { sessionName?:string; activeSessionId: string; onError: (message: string) => void }) {
  const { t, locale } = useI18n();
  const [reports, setReports] = useState<ReportSummary[]>([]);
  const [creating, setCreating] = useState(false);
  const en = locale === "en-US";
  const [turns, setTurns] = useState<ReportTurn[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [turnId, setTurnId] = useState("");
  const selection = useRef(0);
  function clearSelection() {
    ++selection.current;
    setTurns(null);
    setTurnId("");
    setLoading(false);
  }
  useEffect(clearSelection, [activeSessionId]);

  async function selectTurn() {
    const id = ++selection.current;
    setTurns([]);
    setLoading(true);
    try {
      const { turns } = await fetchReportTurns(activeSessionId);
      if (selection.current !== id) return;
      setTurns(turns);
      setTurnId(turns[0]?.id || "");
    } catch (error) {
      if (selection.current === id) {
        clearSelection();
        onError(String(error));
      }
    } finally {
      if (selection.current === id) setLoading(false);
    }
  }
  const request=useRef(0);
  const [failure,setFailure]=useState("");
  const [state,setState]=useState<"loading"|"failed"|"ready">("loading");
  const refresh = async () => {
    const id=++request.current;
    setState("loading");
    try {
      const result=await fetchReports();
      if(id===request.current){ setReports(result.reports); setState("ready"); }
    } catch(error) {
      if(id===request.current){ setState("failed"); setFailure(String(error)); }
    }
  };
  useEffect(() => { void refresh(); }, []);
  const create = async () => {
    if (!activeSessionId) return onError(t("reports.sessionRequired"));
    setCreating(true);
    try {
      await createReport(activeSessionId, (sessionName || activeSessionId)+" · "+t("reports.generatedTitle", { date: new Date().toLocaleString(locale) }), turnId || undefined);
      await refresh();
    } catch (error) { onError((error as Error).message); } finally { setCreating(false); }
  };
  return (
    <div className="h-full overflow-y-auto p-4 sm:px-6 sm:py-5">
      <div className="mx-auto max-w-[1200px]">
        <h1 className="page-title">{t("reports.title")}</h1>
        <p className="page-caption">{t("reports.subtitle")}</p>
        <div className="my-5 flex flex-wrap gap-2 border-y border-zinc-200 py-3">
          <select aria-label={en ? "Report scope" : "报告范围"} className="max-w-full bg-white rounded-lg border px-2 py-1.5 text-sm"
            disabled={creating || !activeSessionId} value={turns ? "one" : "all"}
            onChange={event => event.target.value === "one" ? void selectTurn() : clearSelection()}>
            <option value="all">{en ? "Entire session" : "整个会话"}</option>
            <option value="one">{en ? "One turn" : "指定轮次"}</option>
          </select>
          {turns && <select aria-label={en ? "Analysis turn" : "分析轮次"} className="max-w-full w-64 bg-white rounded-lg border px-2 py-1.5 text-sm"
            disabled={creating || !turns.length} value={turnId} onChange={event => setTurnId(event.target.value)}>
            {!turns.length && <option value="">{loading ? (en ? "Loading…" : "正在加载…") : (en ? "No turns" : "暂无轮次")}</option>}
            {turns.map(turn => <option key={turn.id} value={turn.id}>
              {new Date(turn.created_at).toLocaleString(locale)} · {turn.question || turn.id}
            </option>)}
          </select>}
          <button onClick={create} disabled={creating || !activeSessionId || Boolean(turns && !turnId)} className="primary-button sm:ml-auto">
            {creating ? <Loader2 size={15} /> : <Plus size={15} />}{t("reports.create")}
          </button>
        </div>
        {reports.map(report => (
          <article key={report.id} className="flex flex-wrap items-center gap-3 border-b border-zinc-100 py-3">
            <div className="rounded-lg bg-orange-50 p-2 text-orange-700"><FileText size={18} /></div>
            <div className="min-w-0 flex-1">
              <h2 title={report.title} className="truncate text-sm font-semibold">{report.title}</h2>
              <p className="mt-1 break-all text-xs text-zinc-500">{new Date(report.created_at).toLocaleString(locale)} · {t("reports.sessionId", { id: report.session_id })}</p>
            </div>
            <a href={reportUrl(report.id)} target="_blank" rel="noreferrer" className="secondary-button">
              <Download size={14} />{t("reports.open")}
            </a>
          </article>
        ))}
        {state === "loading" && <p role="status">{en ? "Loading…" : "正在加载…"}</p>}
        {state === "failed" && <div role="alert" className="break-words text-rose-700">
          {failure} <button className="underline" onClick={refresh}>{en ? "Retry loading reports" : "重新加载报告"}</button>
        </div>}
        {state === "ready" && !reports.length && <div className="rounded-xl bg-zinc-50 p-12 text-center text-sm text-zinc-600">
          <FileText size={24} className="mx-auto mb-3 text-zinc-400" />
          {t("reports.empty")}
        </div>}
      </div>
    </div>
  );
}
