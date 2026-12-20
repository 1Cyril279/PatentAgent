// All backend API calls. Vite proxy forwards /api → localhost:8000.
import type {
  HealthResponse, DataSummary, Tool, ToolResult, LLMConfig, SSEEvent,
  SessionSummary, SessionDetail,
  ProviderCredentials, ProviderProfile, ProviderProfileInput, ProviderProbeResult,
  AgentTask, DatasetVersion, SearchCapabilityStatus, TaskEvent,
  CapabilityDefinition, DatasetImportStatus, DatasetRecord, ReportSummary,
} from "./types";
const BASE = "/api";

// Client-created failures use stable semantic identifiers rather than a
// localized sentence. The UI resolves these identifiers with the active
// locale at render time, so a language switch also updates an error that is
// already visible.
export const CLIENT_ERROR_CODES = {
  network: "client.network",
  invalidSse: "client.sse.invalidEvent",
  incompleteSse: "client.sse.incomplete",
} as const;

function clientHttpErrorCode(status: number, statusText?: string): string {
  const suffix = statusText && !/^[A-Za-z ]+$/.test(statusText) ? `:${statusText}` : "";
  return `client.http.${status}${suffix}`;
}

export interface ApiErrorDetail {
  message?: string;
  category?: string;
  stages?: Record<string, { status: string; latency_ms?: number }>;
}

export class ApiError extends Error {
  detail?: ApiErrorDetail;
  status?: number;

  constructor(message: string, detail?: ApiErrorDetail, status?: number) {
    super(message);
    this.name = "ApiError";
    this.detail = detail;
    this.status = status;
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new ApiError(CLIENT_ERROR_CODES.network);
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const raw = (body as { detail?: string | ApiErrorDetail }).detail;
    const detail = typeof raw === "object" && raw ? raw : undefined;
    const message = typeof raw === "string"
      ? raw
      : detail?.message || clientHttpErrorCode(res.status, res.statusText);
    throw new ApiError(message, detail, res.status);
  }
  return res.json();
}

// ── Health ──

export function fetchHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/health");
}

// ── Data ──

function sessionQuery(sessionId?: string): string {
  return sessionId === undefined ? "" : `?session_id=${encodeURIComponent(sessionId)}`;
}

export function fetchDataSummary(sessionId?: string): Promise<DataSummary> {
  return request<DataSummary>("/data/summary" + sessionQuery(sessionId));
}

export type SourceFormat = "auto" | "wos_dii" | "google_patents_jsonl" | "uspto_grant_xml" | "uspto_file_wrapper_json" | "canonical_jsonl";

export function loadData(inputDir: string, sourceFormat: SourceFormat = "auto"): Promise<DataSummary> {
  return request<DataSummary>("/data/load", {
    method: "POST",
    body: JSON.stringify({ input_dir: inputDir, source_format: sourceFormat }),
  });
}

export function fetchDatasets(): Promise<{ datasets: DatasetRecord[]; trace_id?: string }> {
  return request<{ datasets: DatasetRecord[]; trace_id?: string }>("/datasets?compact=true");
}

export function importDirectory(inputDir: string, sourceFormat: SourceFormat) {
  return request<{ import_id: string; dataset_id: string; status: "queued" }>("/datasets/directory-imports", {
    method: "POST", body: JSON.stringify({ input_dir: inputDir, source_format: sourceFormat }),
  });
}

export function cancelImport(id: string) {
  return request<{ status: "cancelling" }>(`/imports/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}

export async function uploadDataset(
  files: File[], name: string, sourceFormat: SourceFormat = "auto", datasetId = "",
): Promise<{ import_id: string; status: string; dataset_id: string; files: string[] }> {
  const form = new FormData();
  files.forEach(file => form.append("files", file));
  form.append("name", name);
  form.append("source_format", sourceFormat);
  if (datasetId) form.append("dataset_id", datasetId);
  let response: Response;
  try {
    response = await fetch(`${BASE}/datasets/imports`, { method: "POST", body: form });
  } catch {
    throw new ApiError(CLIENT_ERROR_CODES.network);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError((body as { detail?: string }).detail || clientHttpErrorCode(response.status, response.statusText));
  }
  return response.json();
}

export function fetchImport(id: string): Promise<DatasetImportStatus> {
  return request<{ import: DatasetImportStatus }>(`/imports/${id}`).then(result => result.import);
}

export function updateDataset(
  id: string, values: { name?: string; status?: "ready" | "archived" },
): Promise<DatasetRecord> {
  return request<{ dataset: DatasetRecord }>(`/datasets/${id}`, {
    method: "PATCH", body: JSON.stringify(values),
  }).then(result => result.dataset);
}

export function fetchDatasetVersions(id: string): Promise<{ versions: DatasetVersion[] }> {
  return request<{ versions: DatasetVersion[] }>(`/datasets/${id}/versions`);
}

// ── Tools ──

export function fetchTools(sessionId?: string): Promise<{ tools: Tool[] }> {
  return request<{ tools: Tool[] }>("/tools" + sessionQuery(sessionId));
}

export function fetchCapabilities(sessionId?: string): Promise<{ capabilities: CapabilityDefinition[] }> {
  return request<{ capabilities: CapabilityDefinition[] }>("/capabilities" + sessionQuery(sessionId));
}

export function fetchSearchStatus(): Promise<SearchCapabilityStatus> {
  return request<SearchCapabilityStatus>("/search/status");
}

export function runTool(name: string, params: Record<string, unknown> = {}, sessionId?: string): Promise<ToolResult> {
  const { reviewSourceId, reviewDigest, ...toolParams } = params;
  return request<ToolResult>(`/tools/${name}`, {
    method: "POST",
    body: JSON.stringify({ params:toolParams, session_id:sessionId, source_execution_id:reviewSourceId, source_digest:reviewDigest }),
  });
}

// ── LLM Config ──

export function configureLLM(config: LLMConfig): Promise<{
  status: string; provider: string; model: string; probe: string; tool_roundtrip: boolean;
  structured_output: boolean;
}> {
  return request("/agent/config", {
    method: "POST",
    body: JSON.stringify(config),
  });
}

export function fetchProviderProfiles(): Promise<{ profiles: ProviderProfile[] }> {
  return request<{ profiles: ProviderProfile[] }>("/llm/profiles");
}

export function createProviderProfile(profile: ProviderProfileInput): Promise<ProviderProfile> {
  return request<ProviderProfile>("/llm/profiles", {
    method: "POST", body: JSON.stringify(profile),
  });
}

export function updateProviderProfile(
  id: string, profile: Partial<ProviderProfileInput>,
): Promise<ProviderProfile> {
  return request<ProviderProfile>(`/llm/profiles/${id}`, {
    method: "PATCH", body: JSON.stringify(profile),
  });
}

export function deleteProviderProfile(id: string): Promise<{ status: string }> {
  return request<{ status: string }>(`/llm/profiles/${id}`, { method: "DELETE" });
}

export function probeProviderProfile(
  id: string, credentials: ProviderCredentials,
): Promise<ProviderProbeResult> {
  return request<ProviderProbeResult>(`/llm/profiles/${id}/probe`, {
    method: "POST", body: JSON.stringify(credentials),
  });
}

export function activateProviderProfile(
  id: string, credentials: ProviderCredentials,
): Promise<ProviderProbeResult> {
  return request<ProviderProbeResult>(`/llm/profiles/${id}/activate`, {
    method: "POST", body: JSON.stringify(credentials),
  });
}

export function discoverProviderModels(
  id: string, credentials: ProviderCredentials,
): Promise<{ models: string[]; latency_ms: number; manual_entry_allowed: boolean }> {
  return request(`/llm/profiles/${id}/models`, {
    method: "POST", body: JSON.stringify(credentials),
  });
}

export function disconnectLLM(): Promise<{ status: string }> {
  return request<{ status: string }>("/llm/disconnect", { method: "POST" });
}

// ── Persistent sessions ──

export function createSession(name = "新会话", datasetVersionId?: string): Promise<SessionSummary> {
  return request<SessionSummary>("/sessions", {
    method: "POST", body: JSON.stringify({ name, dataset_version_id: datasetVersionId }),
  });
}

export function bindSessionDataset(id: string, datasetVersionId: string): Promise<{
  session: SessionSummary; stale_evidence_count: number;
}> {
  return request(`/sessions/${id}/dataset`, {
    method: "PUT", body: JSON.stringify({ dataset_version_id: datasetVersionId }),
  });
}

export function fetchSessions(): Promise<{ sessions: SessionSummary[] }> {
  return request<{ sessions: SessionSummary[] }>("/sessions");
}

export function fetchSession(id: string): Promise<SessionDetail> {
  return request<SessionDetail>(`/sessions/${id}`);
}

export function fetchSessionPage(id: string, beforeId?: number): Promise<SessionDetail> {
  const cursor = beforeId === undefined ? "" : `&before_id=${beforeId}`;
  return request<SessionDetail>(`/sessions/${encodeURIComponent(id)}?message_limit=30${cursor}`);
}

export function renameSession(id: string, name: string): Promise<SessionSummary> {
  return request<SessionSummary>(`/sessions/${id}`, {
    method: "PATCH", body: JSON.stringify({ name }),
  });
}

export function deleteSession(id: string): Promise<{ status: string }> {
  return request<{ status: string }>(`/sessions/${id}`, { method: "DELETE" });
}

export function resynthesizeTurn(
  sessionId: string, turnId: string, responseMode: "detailed" | "concise",
): Promise<{
  text: string; final_status: "completed" | "partial"; answer_present: boolean;
  evidence_refs?: string[]; followup_suggestions?: import("./types").FollowupSuggestion[];
  followup_questions?: string[];
}> {
  return request(`/sessions/${sessionId}/turns/${turnId}/resynthesize`, {
    method: "POST", body: JSON.stringify({ response_mode: responseMode }),
  });
}

// ── Persistent Agent tasks ──

export function fetchTask(id: string): Promise<AgentTask> {
  return request<{ task: AgentTask }>(`/tasks/${id}`).then(result => result.task);
}

export function cancelTask(id: string): Promise<AgentTask> {
  return request<{ task: AgentTask }>(`/tasks/${id}/cancel`, { method: "POST" }).then(result => result.task);
}

export function resumeTask(id: string, responseMode: "detailed" | "concise" = "detailed") {
  return request(`/tasks/${id}/resume`, {
    method: "POST",
    body: JSON.stringify({ response_mode: responseMode }),
  });
}

export function streamTaskEvents(
  id: string,
  onEvent: (event: TaskEvent) => void,
  afterEventId = 0,
): AbortController {
  const controller = new AbortController();
  void (async () => {
    const response = await fetch(`${BASE}/tasks/${id}/events`, {
      headers: afterEventId ? { "Last-Event-ID": String(afterEventId) } : undefined,
      signal: controller.signal,
    });
    if (!response.ok || !response.body) throw new Error(clientHttpErrorCode(response.status, response.statusText));
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";
      for (const block of blocks) {
        const idLine = block.split("\n").find(line => line.startsWith("id: "));
        const dataLine = block.split("\n").find(line => line.startsWith("data: "));
        if (dataLine) {
          const payload = JSON.parse(dataLine.slice(6)) as import("./types").SSEEvent;
          onEvent({
            id: Number(idLine?.slice(4) || 0), task_id: id,
            event_type: payload.type, payload, created_at: "",
          });
        }
      }
    }
  })().catch(error => {
    if ((error as Error).name !== "AbortError") console.error("任务事件恢复失败", error);
  });
  return controller;
}

// ── SSE streaming chat ──

export function streamChat(
  message: string,
  sessionId: string,
  responseMode: "detailed" | "concise",
  onEvent: (event: SSEEvent) => void,
  onDone: () => void,
  onError: (err: Error, afterEventId: number) => void,
  replyToTurnId?: string,
): AbortController {
  const controller = new AbortController();
  let lastEventId = 0;
  let pending: Extract<SSEEvent, { type: "text" }> | undefined;
  let pendingId = 0;
  let frame: number | undefined;
  let timer: number | undefined;

  function flush() {
    if (frame !== undefined) window.cancelAnimationFrame(frame);
    if (timer !== undefined) window.clearTimeout(timer);
    frame = timer = undefined;
    if (!pending) return;
    const event = pending;
    pending = undefined;
    onEvent(event);
    lastEventId = pendingId || lastEventId;
  }
  controller.signal.addEventListener("abort", flush, { once: true });

  (async () => {
    try {
      const response = await fetch(BASE + "/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, session_id: sessionId, response_mode: responseMode, reply_to_turn_id: replyToTurnId }),
        signal: controller.signal,
      });

      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error((body as { detail?: string }).detail || clientHttpErrorCode(response.status, response.statusText));
      }

      if (!response.body) throw new Error(CLIENT_ERROR_CODES.incompleteSse);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let sawDone = false;

      const emit = (block: string) => {
        if (controller.signal.aborted) return;
        const lines = block.split("\n");
        const data = lines.find(line => line.startsWith("data: "));
        if (!data) return;
        const id = Number(lines.find(line => line.startsWith("id: "))?.slice(4) || 0);
        if (id && id <= Math.max(lastEventId, pendingId)) return;
        let event: SSEEvent;
        try {
          event = JSON.parse(data.slice(6)) as SSEEvent;
        } catch {
          throw new Error(CLIENT_ERROR_CODES.invalidSse);
        }
        if (event.type === "text") {
          if (pending && pending.turn_id !== event.turn_id) flush();
          pending = pending ? { ...pending, content: pending.content + event.content } : event;
          pendingId = id;
          if (pending.content.length >= 32768) flush();
          else if (timer === undefined) {
            frame = window.requestAnimationFrame?.(flush);
            timer = window.setTimeout(flush, 80);
          }
          return;
        }
        flush();
        if (event.type === "done") sawDone = true;
        onEvent(event);
        lastEventId = id || lastEventId;
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop() || "";

        for (const line of lines) emit(line);
      }

      // Process remaining buffer
      if (buffer.trim()) emit(buffer.trim());
      flush();

      if (!sawDone) throw new Error(CLIENT_ERROR_CODES.incompleteSse);
      onDone();
    } catch (err) {
      flush();
      if ((err as Error).name !== "AbortError") {
        onError(err instanceof Error ? err : new Error(String(err)), lastEventId);
      }
    } finally {
      controller.signal.removeEventListener("abort", flush);
    }
  })();

  return controller;
}

// ── Report export ──

export function exportReport(messages: { role: string; content: string }[], title: string): Promise<string> {
  return fetch(BASE + "/report/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages, title }),
  }).then(res => res.text());
}

export function createReport(
  sessionId: string, title: string, turnId?: string,
): Promise<ReportSummary> {
  return request<{ report: ReportSummary }>("/reports", {
    method: "POST", body: JSON.stringify({ session_id: sessionId, title, turn_id: turnId }),
  }).then(result => result.report);
}

export function fetchReports(): Promise<{ reports: ReportSummary[] }> {
  return request<{ reports: ReportSummary[] }>("/reports");
}

export interface ReportTurn { id: string; created_at: string; question: string }

export function fetchReportTurns(id: string) {
  return request<{ turns: ReportTurn[] }>(`/sessions/${encodeURIComponent(id)}/report-turns`);
}

export function reportUrl(id: string): string {
  return `${BASE}/reports/${id}`;
}

export function fetchSources() { return request<{ sources: import("./types").SourceDefinition[] }>("/sources"); }
export function createAcquisition(body: import("./types").AcquisitionRequest) { return request<{acquisition: import("./types").AcquisitionStatus}>("/acquisitions", {method:"POST",body:JSON.stringify(body)}); }
export function fetchAcquisition(id:string) { return request<{acquisition:import("./types").AcquisitionStatus}>(`/acquisitions/${encodeURIComponent(id)}`); }
export function cancelAcquisition(id:string) { return request<{acquisition:import("./types").AcquisitionStatus}>(`/acquisitions/${encodeURIComponent(id)}/cancel`,{method:"POST"}); }
export function fetchExecutionRecords(id:string,bin:string,offset=0) { return request<import("./types").ExecutionRecordPage>(`/executions/${encodeURIComponent(id)}/records?bin=${encodeURIComponent(bin)}&offset=${offset}&limit=25`); }
