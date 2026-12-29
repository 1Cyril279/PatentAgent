import { SectionLinks } from "../workbench/SectionLinks";
import { useEffect, useRef, useState } from "react";
import { Globe, Archive, CheckCircle2, Database, Loader2, UploadCloud } from "lucide-react";
import { AcquisitionPanel } from "./AcquisitionPanel";
import { SourceHub } from "../dataSources/SourceHub";
import { bindSessionDataset, cancelImport, fetchDatasetVersions, fetchImport, importDirectory, updateDataset, uploadDataset } from "../../api";
import type { DatasetImportStatus, DatasetRecord, DatasetVersion } from "../../types";
import type { SourceFormat } from "../../api";
import { adapterLabel, importStatusLabel, localizeErrorMessage } from "../../uiLabels";
import { useI18n } from "../../i18n";

export function DatasetsPage({ busy, onBinding, datasets, activeSessionId, activeVersionId, activeDatasetId, onChanged, onError }: {
  busy?: boolean;
  onBinding?: (value:boolean)=>void;
  datasets: DatasetRecord[];
  activeSessionId: string;
  activeVersionId?: string;
  activeDatasetId?: string | null;
  onChanged: (rebound?:boolean) => Promise<void> | void;
  onError: (message: string) => void;
}) {
  const { locale, t } = useI18n();
  const inputRef = useRef<HTMLInputElement>(null);
  const [history, setHistory] = useState<Record<string,DatasetVersion[]>>({});
  const [files, setFiles] = useState<File[]>([]);
  const [name, setName] = useState(() => t("datasets.defaultName"));
  const [format, setFormat] = useState<SourceFormat>("auto");
  const en = locale === "en-US";
  const [saving, setSaving] = useState(false);
  const [paused, setPaused] = useState(false);
  const [notice, setNotice] = useState("");
  const pending = (id:string):DatasetImportStatus => ({id,status:"queued",created_at:"",updated_at:"",metrics:{progress:0}});
  const [sending, setUploading] = useState(false);
  const [directoryLoading, setDirectoryLoading] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [directory, setDirectory] = useState("./my_patents");
  const [job, setJob] = useState<DatasetImportStatus | null>(() => {
    try { const id=sessionStorage.getItem("pendingImport"); return id ? pending(id) : null; }
    catch { return null; }
  });
  const processing = job?.status === "queued" || job?.status === "parsing";
  const uploading = sending || directoryLoading || processing;
  const imported = datasets.find(d=>d.id === job?.metrics?.dataset_id);
  const revision = JSON.stringify(datasets.map(d=>[d.id,d.version_count,d.latest_version.version_id || d.latest_version.id]));
  useEffect(()=>{
    let active=true;
    setHistory({});
    // Older servers have no bound_dataset_id. Only they need a history lookup
    // for an active version that does not match any latest version.
    if (activeDatasetId !== undefined || !activeVersionId || datasets.some(d =>
      (d.latest_version.version_id || d.latest_version.id) === activeVersionId
    )) return;
    for (const d of datasets) {
      if (d.version_count < 2) continue;
      void fetchDatasetVersions(d.id).then(({versions})=>{
        if(active) setHistory(prev=>({...prev,[d.id]:versions}));
      }).catch(e=>{if(active) onError(String(e));});
    }
    return ()=>{active=false;};
  },[revision, activeDatasetId, activeVersionId]);

  useEffect(() => {
    if (paused || !job || !["queued", "parsing"].includes(job.status)) return;
    let active = true;
    let timer: number;
    const poll = async () => {
      try {
        const next = await fetchImport(job.id);
        if (!active) return;
        setJob(next);
        if (["completed", "failed", "interrupted"].includes(next.status)) {
          setUploading(false);
          setCancelling(false);
          try { sessionStorage.removeItem("pendingImport"); } catch { /* unavailable */ }
          await onChanged();
        } else {
          timer = window.setTimeout(poll, 700);
        }
      } catch (error) {
        if (!active) return;
        if ((error as {status?:number}).status === 404) {
          try { sessionStorage.removeItem("pendingImport"); } catch { /* unavailable */ }
          setJob(null);
          setCancelling(false);
        } else setPaused(true);
        setUploading(false);
        onError((error as Error).message);
      }
    };
    timer = window.setTimeout(poll, 700);
    return () => { active = false; window.clearTimeout(timer); };
  }, [job?.id, job?.status, paused]);

  function trackImport(id: string) {
    try { sessionStorage.setItem("pendingImport", id); } catch { /* unavailable */ }
    setJob(pending(id));
    setPaused(false);
    setCancelling(false);
  }

  async function cancelJob() {
    if (!job || !processing || cancelling) return;
    setCancelling(true);
    try {
      await cancelImport(job.id);
      setPaused(false);
    } catch (error) {
      setCancelling(false);
      onError((error as Error).message);
    }
  }

  const startUpload = async () => {
    if (!files.length) return;
    setUploading(true);
    try {
      const created = await uploadDataset(files, name, format);
      trackImport(created.import_id);
    } catch (error) {
      setUploading(false);
      onError((error as Error).message);
    }
  };

  const bind = async (versionId: string) => {
    if (!activeSessionId) return onError(t("datasets.createSessionRequired"));
    if (activeVersionId !== versionId && !window.confirm(t("datasets.switchConfirm"))) return;
    try {
      setSaving(true);
      onBinding?.(true);
      const result = await bindSessionDataset(activeSessionId, versionId);
      setNotice(en ? "Outdated results: " + result.stale_evidence_count : "已过期的工具证据数量：" + result.stale_evidence_count);
      await onChanged(true);
    } catch (error) {
      onError((error as Error).message);
    } finally { setSaving(false); onBinding?.(false); }
  };

  async function archive(dataset:DatasetRecord) {
    if (!confirm((en ? "Archive this dataset in the library? " : "确认将此数据集标为归档？") + dataset.name)) return;
    setSaving(true);
    try { await updateDataset(dataset.id,{status:"archived"}); await onChanged(); }
    catch(e) { onError(String(e)); }
    finally { setSaving(false); }
  }

  const loadDirectory = async () => {
    setDirectoryLoading(true);
    try {
      const created = await importDirectory(directory.trim(), format);
      trackImport(created.import_id);
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setDirectoryLoading(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto p-4 sm:px-6 sm:py-5">
      <div className="mx-auto max-w-[1200px] space-y-4">
        <div><h1 className="page-title">{t("datasets.title")}</h1><p className="page-caption">{t("datasets.subtitle")}</p></div>
        <SectionLinks items={[
          { id: "sources", label: en ? "Sources" : "数据源", icon: Globe },
          { id: "upload", label: en ? "Import" : "本地导入", icon: UploadCloud },
          { id: "library", label: en ? "Library" : "数据集库", icon: Database },
        ]} />
        <div id="sources" tabIndex={-1} className="scroll-mt-14"><SourceHub changed={onChanged}/></div>
        <p className="text-xs text-slate-600">{en ? "The EPO form below runs separately from source management." : "下方 EPO 表单单独执行，不参与上方的采集任务。"}</p>
        <AcquisitionPanel onChanged={onChanged} onError={onError}/>
        <section id="upload" tabIndex={-1} className="scroll-mt-14 grid gap-5 page-panel p-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,360px)]">
          <button type="button" onClick={() => inputRef.current?.click()} className="min-h-44 rounded-xl border border-dashed border-zinc-300 bg-zinc-50 p-6 text-center hover:border-zinc-500">
            <UploadCloud className="mx-auto h-9 w-9 text-zinc-700" />
            <div className="mt-3 font-semibold text-slate-800">{t("datasets.chooseFiles")}</div>
            <div className="mt-1 text-xs text-slate-500">{t("datasets.fileSupport")}</div>
            {files.length > 0 && <div className="mt-3 text-xs text-zinc-700">{t("datasets.selectedFiles", { count: files.length, size: (files.reduce((sum, file) => sum + file.size, 0) / 1024 / 1024).toFixed(1) })}</div>}
            <input ref={inputRef} type="file" multiple accept=".txt,.jsonl,.json,.xml" className="hidden" onChange={event => setFiles(Array.from(event.target.files || []))} />
          </button>
          <div className="space-y-3">
            <label className="block text-xs font-medium text-slate-600">{t("datasets.name")}<input value={name} onChange={event => setName(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm" /></label>
            <label className="block text-xs font-medium text-slate-600">{t("datasets.format")}<select value={format} onChange={event => setFormat(event.target.value as SourceFormat)} className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"><option value="canonical_jsonl">{adapterLabel("canonical_jsonl",locale)}</option><option value="auto">{t("datasets.autoFormat")}</option><option value="wos_dii">{t("datasets.formatWos")}</option><option value="google_patents_jsonl">{t("datasets.formatGoogle")}</option><option value="uspto_grant_xml">{t("datasets.formatUsptoGrant")}</option><option value="uspto_file_wrapper_json">{t("datasets.formatUsptoWrapper")}</option></select><span className="mt-1 block text-[10px] font-normal text-slate-400">{t("datasets.formatHelp")}</span></label>
            <button onClick={startUpload} disabled={!files.length || uploading} className="flex w-full items-center justify-center gap-2 rounded-lg bg-zinc-900 py-2.5 text-sm font-semibold text-white disabled:opacity-50">{uploading ? <Loader2 className="h-4 w-4 animate-spin" /> : <UploadCloud className="h-4 w-4" />}{t("datasets.upload")}</button>
            {paused && <button className="text-zinc-700" onClick={()=>setPaused(false)}>{en?"Retry status check":"重新查询导入进度"}</button>}
            {processing && <button disabled={cancelling} className="text-sm text-rose-700 disabled:opacity-50" onClick={cancelJob}>
              {cancelling ? (en ? "Cancelling…" : "正在取消…") : (en ? "Cancel import" : "取消导入")}
            </button>}
            {job?.status==="completed" && job.metrics?.deduplicated && <p role="status" className="text-sm break-all">
              {en?"Identical records found. Reused existing dataset: ":"内容相同，已复用已有数据集，保留原名称："}
              <a className="underline" href={"#"+job.metrics.dataset_id} onClick={e=>{e.preventDefault();document.getElementById(job.metrics!.dataset_id!)?.scrollIntoView();}}>{imported?.name || job.metrics.dataset_id}</a> · {job.dataset_version_id}
            </p>}
            {job && <div role="status" className={`rounded-lg p-3 text-xs ${job.status === "failed" && job.error_category !== "cancelled" ? "bg-rose-50 text-rose-700" : "bg-slate-50 text-slate-600"}`}>
              <div className="flex justify-between">
                <span>{job.error_category === "cancelled" ? (en ? "Import cancelled" : "导入已取消") : importStatusLabel(job.status, locale)}</span>
                <span>{job.metrics?.progress || 0}%</span>
              </div>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-200"><div className="h-full bg-zinc-900 transition-all" style={{ width: `${job.metrics?.progress || 0}%` }} /></div>
              {job.error && job.error_category !== "cancelled" && <p className="mt-2">{localizeErrorMessage(job.error, locale)}</p>}
            </div>}
          </div>
        </section>

        <details className="page-panel p-4">
          <summary className="cursor-pointer text-sm font-semibold text-slate-700">{t("datasets.advancedImport")}</summary>
          <div className="mt-4 flex flex-col gap-2 sm:flex-row"><input value={directory} onChange={event => setDirectory(event.target.value)} className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-2 text-sm" aria-label={t("datasets.directoryAria")} /><button onClick={loadDirectory} disabled={uploading || !directory.trim()} className="flex items-center justify-center gap-2 rounded-lg bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50">{directoryLoading && <Loader2 className="h-4 w-4 animate-spin" />}{t("datasets.loadDirectory")}</button></div>
          <p className="mt-2 text-[11px] text-slate-400">{t("datasets.directoryHelp")}</p>
        </details>

        <section id="library" tabIndex={-1} className="scroll-mt-14">
          <div className="mb-3 flex items-center justify-between"><h2 className="font-semibold text-slate-800">{t("datasets.library")}</h2><span className="text-xs text-slate-400">{t("datasets.count", { count: datasets.length })}</span></div>
          {notice && <p role="status">{notice}</p>}<div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            {datasets.map(dataset => {
              const versionId = dataset.latest_version.id || dataset.latest_version.version_id || "";
              const latest = versionId === activeVersionId;
              const active = latest || dataset.id === activeDatasetId || Boolean(activeVersionId && history[dataset.id]?.some(v=>(v.id || v.version_id)===activeVersionId));
              return <article id={dataset.id} key={dataset.id} className={`min-w-0 [overflow-wrap:anywhere] rounded-xl border bg-white p-4 ${active ? "border-emerald-500" : "border-slate-200"}`}>
                <div className="flex items-start justify-between"><div className="rounded-lg bg-slate-100 p-2 text-slate-600"><Database className="h-5 w-5" /></div>{active && <span className="flex items-center gap-1 text-[10px] text-emerald-600"><CheckCircle2 className="h-3 w-3" />{t("datasets.currentSession")}</span>}</div>
                <h3 className="mt-3 truncate font-semibold text-slate-800">{dataset.name}</h3>
                <p className="mt-1 text-xs text-slate-500">{t("datasets.versions", { records: dataset.latest_version.record_count.toLocaleString(), versions: dataset.version_count, adapter: adapterLabel(dataset.latest_version.adapter, locale) })}</p>
                {active && !latest && <p className="text-xs break-all">{en?"Bound":"当前版本"} {activeVersionId} · {en?"Latest":"最新版"} {versionId}</p>}
                <details className="mt-3 text-xs" onToggle={async e=>{if(e.currentTarget.open && !history[dataset.id]){try{const result=await fetchDatasetVersions(dataset.id);setHistory(previous=>({...previous,[dataset.id]:result.versions}));}catch(error){onError((error as Error).message);}}}}><summary className="cursor-pointer text-zinc-700">{t("datasets.history")}</summary>{(history[dataset.id] || []).map(version=>{const id=version.id || version.version_id || "";return <div key={id} className="mt-2 space-y-1 rounded border p-2"><p className="break-all font-mono">{id}</p><p>{version.created_at} · {version.record_count}</p><pre className="overflow-auto">{JSON.stringify(version.field_coverage,null,2)}</pre><button disabled={busy || saving || id===activeVersionId} onClick={()=>bind(id)} className="rounded bg-zinc-100 px-2 py-1">{id===activeVersionId?t("datasets.bound"):t("datasets.bind")}</button></div>;})}</details>
                <div className="mt-4 grid grid-cols-2 gap-2"><button disabled={busy || saving || latest || !versionId} onClick={() => bind(versionId)} className="rounded-lg bg-zinc-900 px-3 py-2 text-xs font-medium text-white disabled:bg-slate-200 disabled:text-slate-500">{latest ? t("datasets.bound") : active ? (en?"Switch to latest":"切换到最新版") : t("datasets.bind")}</button><button disabled={busy || saving || dataset.status==="archived"} onClick={()=>archive(dataset)} className="flex items-center justify-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-600"><Archive className="h-3.5 w-3.5" />{dataset.status==="archived" ? (en?"Archived":"已归档") : t("datasets.archive")}</button></div>
              </article>;
            })}
            {!datasets.length && <div className="col-span-full rounded-2xl border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">{t("datasets.empty")}</div>}
          </div>
        </section>
      </div>
    </div>
  );
}
