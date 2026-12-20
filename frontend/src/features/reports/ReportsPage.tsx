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
  return <div className="h-full overflow-y-auto p-5 md:p-8"><div className="mx-auto max-w-5xl"><div className="flex flex-wrap items-start justify-between gap-4"><div className="min-w-0"><h1 className="text-2xl font-bold">{t("reports.title")}</h1><p className="mt-1 text-sm text-slate-500">{t("reports.subtitle")}</p></div>
        <div className="flex flex-wrap min-w-0 gap-2">
          <select aria-label={en ? "Report scope" : "报告范围"} className="max-w-full bg-white rounded-lg border px-2 text-sm"
            disabled={creating || !activeSessionId} value={turns ? "one" : "all"}
            onChange={event => event.target.value === "one" ? void selectTurn() : clearSelection()}>
            <option value="all">{en ? "Entire session" : "整个会话"}</option>
            <option value="one">{en ? "One turn" : "指定轮次"}</option>
          </select>
          {turns && <select aria-label={en ? "Analysis turn" : "分析轮次"} className="max-w-full w-64 bg-white rounded-lg border px-2 text-sm"
            disabled={creating || !turns.length} value={turnId} onChange={event => setTurnId(event.target.value)}>
            {!turns.length && <option value="">{loading ? (en ? "Loading…" : "正在加载…") : (en ? "No turns" : "暂无轮次")}</option>}
            {turns.map(turn => <option key={turn.id} value={turn.id}>
              {new Date(turn.created_at).toLocaleString(locale)} · {turn.question || turn.id}
            </option>)}
          </select>}
          <button onClick={create} disabled={creating || !activeSessionId || Boolean(turns && !turnId)} className="flex max-w-full shrink-0 items-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">{creating ? <Loader2 className="h-4 w-4" /> : <Plus className="h-4 w-4" />}{t("reports.create")}</button>
        </div>
      </div><div className="mt-6 space-y-3">{reports.map(report => <article key={report.id} className="flex flex-wrap items-center gap-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm"><div className="rounded-xl bg-blue-50 p-3 text-blue-600"><FileText className="h-5 w-5" /></div><div className="min-w-0 flex-1"><h3 className="truncate font-semibold text-slate-800">{report.title}</h3><p className="mt-1 text-xs text-slate-400">{new Date(report.created_at).toLocaleString()} · {t("reports.sessionId", { id: report.session_id })}</p></div><a href={reportUrl(report.id)} target="_blank" rel="noreferrer" className="flex shrink-0 items-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-600 hover:border-blue-200 hover:text-blue-700"><Download className="h-3.5 w-3.5" />{t("reports.open")}</a></article>)}{state==="loading" && <p role="status">{locale==="en-US"?"Loading…":"正在加载…"}</p>}{state==="failed" && <div role="alert" className="break-words text-rose-700">{failure} <button className="underline" onClick={refresh}>{locale==="en-US"?"Retry loading reports":"重新加载报告"}</button></div>}{state==="ready" && !reports.length && <div className="rounded-2xl border border-dashed border-slate-300 p-12 text-center text-sm text-slate-500">{t("reports.empty")}</div>}</div></div></div>;
}
