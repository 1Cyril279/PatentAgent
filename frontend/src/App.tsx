import { quickToolStep } from "./features/tools/quickToolStep";
import { useCallback, useState, useEffect, useLayoutEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { MessageBubble } from "./components/MessageBubble";
import { LLMAdvancedSettings } from "./components/LLMAdvancedSettings";
import { localizeErrorMessage, toolLabel } from "./uiLabels";
import {
  fetchHealth, runTool, streamChat,
  createSession, fetchSessions, fetchSessionPage, renameSession, deleteSession,
  resynthesizeTurn, fetchProviderProfiles, disconnectLLM,
  fetchTask, streamTaskEvents,
} from "./api";
import type { Message, ToolStep, SessionSummary, ProviderProfile } from "./types";
import { normalizeAssistantContent } from "./finalAnswer";
import { useMessageState } from "./features/agent/useMessageState";
import { datasetKeys, useDataSummaryQuery, useDatasetsQuery } from "./features/datasets/queries";
import { providerKeys, useHealthQuery, useProviderProfilesQuery } from "./features/providers/queries";
import { sessionKeys, useSessionsQuery } from "./features/sessions/queries";
import { messagesFromSession } from "./features/sessions/restoreMessages";
import { toolKeys, useCapabilitiesQuery, useSearchStatusQuery, useToolsQuery } from "./features/tools/queries";
import { AppShell, type WorkbenchRoute } from "./features/workbench/AppShell";
import { Composer } from "./features/workbench/Composer";
import { Overview } from "./features/workbench/Overview";
import { SessionTree } from "./features/workbench/SessionTree";
import { CapabilitiesPage } from "./features/capabilities/CapabilitiesPage";
import { DatasetsPage } from "./features/datasets/DatasetsPage";
import { ReportsPage } from "./features/reports/ReportsPage";
import { SettingsPage } from "./features/settings/SettingsPage";
import { QuickToolReturnPrompt } from "./features/tools/QuickToolReturnPrompt";
import { useI18n, type TranslationKey, type TranslationParams } from "./i18n";

const QUICK_TOOL_CHAT_PROMPT_KEY = "patentagent_skip_quick_tool_chat_prompt";

// History rows keep stable callbacks but always use the active session and tool state.
function useCurrentHandler<Args extends unknown[]>(handler: (...args: Args) => void) {
  const current = useRef(handler);
  useLayoutEffect(() => { current.current = handler; });
  return useCallback((...args: Args) => current.current(...args), []);
}

type AppError = { key: TranslationKey; params?: TranslationParams } | { raw: string };

function renderAppError(error: AppError | null, locale: "zh-CN" | "en-US", t: (key: TranslationKey, params?: TranslationParams) => string): string | null {
  if (!error) return null;
  if ("raw" in error) return localizeErrorMessage(error.raw, locale);
  const params = error.params
    ? { ...error.params, ...(typeof error.params.message === "string"
      ? { message: localizeErrorMessage(error.params.message, locale) } : {}) }
    : undefined;
  return t(error.key, params);
}

function routeFromPath(pathname: string): WorkbenchRoute {
  if (pathname.startsWith("/datasets")) return "datasets";
  if (pathname.startsWith("/capabilities")) return "capabilities";
  if (pathname.startsWith("/reports")) return "reports";
  if (pathname.startsWith("/settings")) return "settings";
  return "chat";
}

export default function App() {
  const { locale, t } = useI18n();
  const queryClient = useQueryClient();
  const [activeSessionId, setActiveSessionId] = useState("");
  const healthQuery = useHealthQuery();
  const sessionQueriesEnabled = healthQuery.isSuccess && Boolean(activeSessionId);
  const toolsQuery = useToolsQuery(sessionQueriesEnabled, activeSessionId || undefined);
  const searchStatusQuery = useSearchStatusQuery(healthQuery.isSuccess);
  const profilesQuery = useProviderProfilesQuery(healthQuery.isSuccess);
  const summaryQuery = useDataSummaryQuery(sessionQueriesEnabled, activeSessionId || undefined);
  const sessionsQuery = useSessionsQuery();
  const datasetsQuery = useDatasetsQuery();
  const capabilitiesQuery = useCapabilitiesQuery(sessionQueriesEnabled, activeSessionId || undefined);

  const dataSummary = !summaryQuery.isError ? summaryQuery.data || null : null;
  const availableTools = !toolsQuery.isError ? toolsQuery.data?.tools || [] : [];
  const providerProfiles = profilesQuery.data?.profiles || [];
  const sessions = sessionsQuery.data?.sessions || [];
  const datasets = datasetsQuery.data?.datasets || [];
  const capabilities = !capabilitiesQuery.isError ? capabilitiesQuery.data?.capabilities || [] : [];
  const backendOnline = healthQuery.isError ? false : healthQuery.data ? true : null;
  const llmConfigured = Boolean(healthQuery.data?.agent_configured);
  const connectedProfileId = healthQuery.data?.connected_profile?.id || "";
  const connectedSnapshot = healthQuery.data?.connected_profile || null;

  // ── State ──
  const [quickToolLoading, setQuickToolLoading] = useState<string | null>(null);
  const [showQuickToolChatPrompt, setShowQuickToolChatPrompt] = useState(false);
  const [skipQuickToolChatPrompt, setSkipQuickToolChatPrompt] = useState(() => {
    try {
      return window.localStorage.getItem(QUICK_TOOL_CHAT_PROMPT_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [error, setError] = useState<AppError | null>(null);
  const sessionSwitchRequestRef = useRef(0);
  const [route, setRoute] = useState<WorkbenchRoute>(() => routeFromPath(window.location.pathname));

  // LLM
  const [showAdvancedLLM, setShowAdvancedLLM] = useState(false);
  const [isConnecting, setIsConnecting] = useState(false);

  // Chat
  const [messages, setMessages] = useMessageState([
    {
      id: "welcome",
      role: "assistant",
      // Keep the stable message identity in state; MessageBubble resolves the
      // current locale when it renders this welcome message.
      content: "",
    },
  ]);
  const [drafts, setDrafts] = useState<Record<string,string>>({});
  const inputText = drafts[activeSessionId] || "";
  const setInputText = (value: string) => setDrafts(prev => ({...prev, [activeSessionId]: value}));
  const lastUserQuery = [...messages].reverse().find(m => m.role === "user")?.content;
  const [switching, setSwitching] = useState(true);
  const [mutating, setMutating] = useState(false);
  const [failedSession, setFailedSession] = useState("");
  const [notice, setNotice] = useState("");
  const [toolFailure, setToolFailure] = useState<{name:string; params:Record<string,unknown>; error:string}>();
  const recovery = useRef<AbortController | null>(null);
  const currentId = useRef("");
  const en = locale === "en-US";
  const [isStreaming, setIsStreaming] = useState(false);
  const [pendingClarificationTurnId, setPendingClarificationTurnId] = useState<string | undefined>();
  const [responseMode, setResponseMode] = useState<"detailed" | "concise">("detailed");
  const abortRef = useRef<AbortController | null>(null);
  const activeAgentMessageIdRef = useRef<string | null>(null);
  const activeTurnIdRef = useRef<string | null>(null);
  const sessionInitializationStartedRef = useRef(false);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const previousHeight = useRef<number | null>(null);
  // Keep one page of bubbles mounted even after many history loads.
  const windowSize = 80;
  const [newer, setNewer] = useState(0);
  const windowEnd = Math.max(0, messages.length - newer);
  const windowStart = Math.max(0, windowEnd - windowSize);
  const [beforeId, setBeforeId] = useState<number | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);

  useEffect(() => {
    const onPopState = () => {
      const next = routeFromPath(location.pathname);
      setRoute(next);
      const target = next === "chat" ? location.pathname.split("/")[2] : "";
      if (mutating || isStreaming || quickToolLoading || !target || target === "new") {
        if (next === "chat" && currentId.current) history.replaceState({}, "", "/chat/" + currentId.current);
        return;
      }
      if (target !== currentId.current || switching) void handleSwitchSession(target, true);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  });

  const navigate = (next: WorkbenchRoute) => {
    const path = next === "chat" ? `/chat/${activeSessionId || "new"}` : `/${next}`;
    window.history.pushState({}, "", path);
    setRoute(next);
  };

  useEffect(() => {
    const queryError = summaryQuery.error || toolsQuery.error || capabilitiesQuery.error;
    if (queryError) setError({ key: "errors.dataSummary", params: { message: (queryError as Error).message } });
  }, [summaryQuery.error, toolsQuery.error, capabilitiesQuery.error, t]);


  useEffect(() => {
    if (sessionInitializationStartedRef.current || sessionsQuery.isPending) return;
    sessionInitializationStartedRef.current = true;
    const initializeSessions = async () => {
      try {
        if (sessionsQuery.isError) throw sessionsQuery.error;
        const listed = sessionsQuery.data.sessions;
        const pathSession = window.location.pathname.startsWith("/chat/")
          ? decodeURIComponent(window.location.pathname.slice("/chat/".length)) : "";
        let selected = pathSession === "new" ? "" : pathSession;
        if (!selected) {
          try { selected = localStorage.getItem("patentagent_session_id") || ""; }
          catch { /* The first listed session is the fallback. */ }
        }
        let available = listed;
        if (!available.some(item => item.id === selected)) {
          if (available.length) selected = available[0].id;
          else {
            const created = await createSession(t("session.new"));
            available = [created];
            selected = created.id;
          }
        }
        queryClient.setQueryData(sessionKeys.all, { sessions: available });
        await handleSwitchSession(selected);
      } catch (e) {
        setSwitching(false); setFailedSession("init"); setError({ key: "errors.sessionInit", params: { message: (e as Error).message } });
      }
    };
    initializeSessions();
  }, [queryClient, sessionsQuery.data, sessionsQuery.error, sessionsQuery.isPending, t]);

  // Welcome placeholders are represented by the overview, never by a chat bubble.
  const isOverview = !beforeId && messages.every(message => message.id.startsWith("welcome"));
  useLayoutEffect(() => {
    if (isOverview) {
      if (scroller.current) scroller.current.scrollTop = 0;
    } else if (previousHeight.current !== null && scroller.current) {
      scroller.current.scrollTop += scroller.current.scrollHeight - previousHeight.current;
      previousHeight.current = null;
    } else if (followLatest.current) {
      messagesEndRef.current?.scrollIntoView({ behavior: "auto" });
    }
  }, [messages, route, newer, isOverview]);

  const refreshSessionList = async () => {
    const result = await fetchSessions();
    queryClient.setQueryData(sessionKeys.all, result);
    return result.sessions;
  };

  const refreshProviderProfiles = async (): Promise<ProviderProfile[]> => {
    const [profileResult, health] = await Promise.all([fetchProviderProfiles(), fetchHealth()]);
    queryClient.setQueryData(providerKeys.profiles, profileResult);
    queryClient.setQueryData(providerKeys.health, health);
    return profileResult.profiles;
  };

  const sessionBusy = switching || mutating || isStreaming || Boolean(quickToolLoading);
  const restore = (detail: Awaited<ReturnType<typeof fetchSessionPage>>, id: string) => {
    const restored = messagesFromSession(detail);
    setBeforeId(detail.before_id ?? null);
    previousHeight.current = null;
    setNewer(0);
    followLatest.current = true;
    setPendingClarificationTurnId([...restored].reverse().find(m => m.clarification)?.clarification?.turnId);
    setMessages(restored.length ? restored : [{id:"welcome-" + id, role:"assistant", content:""}]);
  };

  function changeWindow(skip: number) {
    previousHeight.current = null;
    followLatest.current = skip === 0;
    setNewer(skip);
    if (scroller.current) scroller.current.scrollTop = 0;
  }

  async function loadOlder() {
    if (windowStart > 0) {
      changeWindow(newer + Math.min(windowStart, windowSize));
      return;
    }
    if (!beforeId || loadingOlder || sessionBusy) return;
    const request = sessionSwitchRequestRef.current;
    setLoadingOlder(true);
    try {
      const page = await fetchSessionPage(activeSessionId, beforeId);
      if (request !== sessionSwitchRequestRef.current || activeSessionId !== currentId.current) return;
      const older = messagesFromSession(page);
      const overflow = Math.max(0, windowEnd + older.length - windowSize);
      if (overflow) changeWindow(newer + overflow);
      else previousHeight.current = scroller.current?.scrollHeight ?? null;
      followLatest.current = false;
      setBeforeId(page.before_id ?? null);
      setMessages(current => [...older, ...current]);
    } catch (e) {
      if (request === sessionSwitchRequestRef.current) setError({ raw: String(e) });
    } finally { setLoadingOlder(false); }
  }

  async function handleSwitchSession(id: string, fromHistory = false) {
    if (isStreaming || quickToolLoading || (!fromHistory && id === currentId.current)) return;
    const request = ++sessionSwitchRequestRef.current;
    recovery.current?.abort();
    setSwitching(true);
    setError(null);
    setFailedSession("");
    try {
      const detail = await fetchSessionPage(id);
      if (request !== sessionSwitchRequestRef.current) return;
      currentId.current = id;
      setActiveSessionId(id);
      restore(detail, id);
      setToolFailure(undefined);
      setNotice("");
      setShowQuickToolChatPrompt(false);
      try { localStorage.setItem("patentagent_session_id", id); } catch { /* storage unavailable */ }
    } catch (e) {
      if (request !== sessionSwitchRequestRef.current) return;
      setFailedSession(id);
      setError({raw:String(e)});
    } finally {
      if (request === sessionSwitchRequestRef.current) {
        if (routeFromPath(location.pathname) === "chat" && currentId.current)
          history.replaceState({}, "", "/chat/" + currentId.current);
        setSwitching(false);
      }
    }
  }

  async function mutateSession(action: () => Promise<void>) {
    if (sessionBusy) return;
    setMutating(true);
    try { await action(); }
    catch (e) { setError({raw:String(e)}); }
    finally { setMutating(false); }
  }

  const handleNewSession = () => mutateSession(async () => {
    const created = await createSession(t("session.newNumber", { number: sessions.length + 1 }), healthQuery.data?.dataset_snapshot?.version_id);
    await refreshSessionList();
    await handleSwitchSession(created.id);
  });

  const handleRenameSession = (session: SessionSummary) => mutateSession(async () => {
    const name = window.prompt(t("session.renamePrompt"), session.name);
    if (!name?.trim()) return;
    await renameSession(session.id, name.trim());
    await refreshSessionList();
  });

  const handleDeleteSession = (session: SessionSummary) => mutateSession(async () => {
    if (!window.confirm(t("session.deleteConfirm", { name: session.name }))) return;
    await deleteSession(session.id);
    setDrafts(prev => { const copy={...prev}; delete copy[session.id]; return copy; });
    if (session.id === currentId.current) {
      currentId.current = "";
      setActiveSessionId("");
      setMessages([]);
      recovery.current?.abort();
    }
    const remaining = await fetchSessions();
    queryClient.setQueryData(sessionKeys.all, remaining);
    if (!currentId.current) {
      const next = remaining.sessions[0] || await createSession(t("session.new"));
      await refreshSessionList();
      await handleSwitchSession(next.id);
    }
  });

  // ── LLM config ──
  const selectedProfile = providerProfiles.find(profile => profile.selected)
    || providerProfiles.find(profile => profile.id === connectedProfileId);

  const handleDisconnectLLM = async () => {
    if (isStreaming || !llmConfigured) return;
    setIsConnecting(true);
    setError(null);
    try {
      await disconnectLLM();
      await refreshProviderProfiles();
    } catch (e) {
      setError({ key: "errors.disconnect", params: { message: (e as Error).message } });
    } finally {
      setIsConnecting(false);
    }
  };

  // ── Quick tool ──
  const handleQuickTool = async (toolName: string, params: Record<string, unknown> = {}) => {
    if (sessionBusy) return;
    changeWindow(0);
    if (!activeSessionId || summaryQuery.isPending) {
      setError({key:"errors.sessionInitializing"});
      return;
    }
    if (!dataSummary) {
      setError({ key: "errors.dataRequired" });
      return;
    }
    setError(null);
    setToolFailure(undefined);
    setNotice("");
    setQuickToolLoading(toolName);
    try {
      const result = await runTool(toolName, params, activeSessionId || undefined);
      console.log("[PatentAgent] Tool result:", toolName, result.result_type);
      const stepId = "qt-" + Date.now();
      const step: ToolStep = quickToolStep(result, toolName, params, stepId);
      setMessages(prev => [...prev, {
        id: Date.now().toString(),
        role: "system",
        content: result.summary || "",
        contentKey: result.summary ? undefined : "tool.completed",
        contentParams: result.summary ? undefined : { tool: toolName },
        steps: [step],
      }]);
      if (route === "capabilities" && skipQuickToolChatPrompt) setNotice(en ? "Tool completed" : "工具执行完成");
      if (route === "capabilities" && !skipQuickToolChatPrompt) {
        setShowQuickToolChatPrompt(true);
      }
      refreshSessionList().catch(() => undefined);
    } catch (e) {
      console.error("[PatentAgent] Quick tool failed:", toolName, e);
      const message = (e as Error).message;
      setToolFailure({name:toolName,params,error:message});
      setMessages(prev => [...prev, {
        id: `qt-error-${Date.now()}`, role: "system", content: "",
        steps: [{ id: `qt-error-step-${Date.now()}`, tool: toolName,
          status: "failed", error: message, parameters: params }],
      }]);
    } finally {
      setQuickToolLoading(null);
    }
  };

  const handleQuickToolPromptPreference = (checked: boolean) => {
    setSkipQuickToolChatPrompt(checked);
    try {
      if (checked) window.localStorage.setItem(QUICK_TOOL_CHAT_PROMPT_KEY, "1");
      else window.localStorage.removeItem(QUICK_TOOL_CHAT_PROMPT_KEY);
    } catch {
      // A restricted browser storage context should not block tool execution.
    }
  };

  const handleReturnToChat = () => {
    setShowQuickToolChatPrompt(false);
    navigate("chat");
  };

  // ── Agent chat (SSE streaming) ──
  const handleSendMessage = (textOverride?: string, replyToTurnId?: string) => {
    const text = (textOverride ?? inputText).trim();
    if (!text) return;

    if (sessionBusy) return;
    changeWindow(0);
    if (!activeSessionId || summaryQuery.isPending) {
      setError({key:"errors.sessionInitializing"});
      return;
    }
    if (!dataSummary) {
      setError({ key: "errors.dataRequired" });
      return;
    }
    if (!llmConfigured) {
      setError({ key: "errors.llmRequired" });
      return;
    }

    if (textOverride === undefined) setInputText("");
    recovery.current?.abort();
    ++sessionSwitchRequestRef.current;
    setError(null);
    setIsStreaming(true);

    setNewer(0);
    followLatest.current = true;
    // Add user message
    const userMsg: Message = {
      id: "u-" + Date.now(),
      role: "user",
      content: text,
    };
    setMessages(prev => [...prev, userMsg]);

    // Placeholder agent message
    const agentId = "a-" + Date.now();
    activeAgentMessageIdRef.current = agentId;
    setMessages(prev => [...prev, {
      id: agentId,
      role: "assistant",
      content: "",
      steps: [],
    }]);

    const updateAgent = (updater: (msg: Message) => Message) => {
      setMessages(prev => prev.map(m => m.id === agentId ? updater(m) : m));
    };

    // Start SSE stream
    const effectiveReplyToTurnId = replyToTurnId || pendingClarificationTurnId;
    const controller = streamChat(
      text,
      activeSessionId,
      responseMode,
      (event) => {
        if ("turn_id" in event && event.turn_id) activeTurnIdRef.current = event.turn_id;
        switch (event.type) {
          case "intent":
            updateAgent(m => ({
              ...m,
              turnId: event.turn_id || m.turnId,
              intent: event.goal || event.analysis_type,
            }));
            break;
          case "plan":
            updateAgent(m => ({
              ...m,
              plan: { steps: event.steps || [], costWeight: event.cost_weight },
              streamStatus: undefined,
              streamStatusKey: event.requires_confirmation ? "chat.analysisPlanWaiting" : "chat.analysisPlanReady",
              streamStatusParams: undefined,
            }));
            break;
          case "synthesis":
            updateAgent(m => ({
              ...m,
              turnId: event.turn_id,
              streamStatus: undefined,
              streamStatusKey: event.status === "fallback" ? "chat.synthesisFallback" : "chat.synthesisEvidence",
              streamStatusParams: undefined,
            }));
            break;
          case "clarification":
            setPendingClarificationTurnId(event.turn_id);
            updateAgent(m => ({
              ...m,
              turnId: event.turn_id,
              content: event.question,
              streamStatus: undefined,
              streamStatusKey: undefined,
              streamStatusParams: undefined,
              clarification: {
                turnId: event.turn_id,
                missingFields: event.missing_fields,
                allowDefaults: event.allow_defaults,
              },
              followupQuestions: [],
              defaultFollowup: event.allow_defaults,
            }));
            break;
          case "step": {
            const stableStepId = event.execution_id || event.tool;
            const s: ToolStep = {
              id: stableStepId,
              tool: event.tool,
              status: event.status,
              duration_ms: event.duration_ms,
              chart_html: event.chart_html,
              error: event.error,
              summary: event.summary,
              methodology: event.methodology,
              data_quality: event.data_quality,
              warnings: event.warnings,
              parameters: event.parameters,
              result: event.result,
              execution_id: event.execution_id,
              origin: event.origin,
            };
            updateAgent(m => {
              const steps = [...(m.steps || [])];
              const index = steps.findIndex(item =>
                (event.execution_id && item.execution_id === event.execution_id) ||
                (!event.execution_id && item.tool === event.tool && item.status === "running")
              );
              if (index >= 0) steps[index] = { ...steps[index], ...s };
              else steps.push(s);
              return { ...m, turnId: event.turn_id || m.turnId, steps };
            });
            break;
          }
          case "text":
            updateAgent(m => ({
              ...m,
              content: m.clarification ? m.content : m.content + event.content,
              streamStatus: undefined,
              streamStatusKey: undefined,
              streamStatusParams: undefined,
              contentKey: undefined,
              contentParams: undefined,
            }));
            break;
          case "strategy":
            updateAgent(m => ({
              ...m,
              recommendations: event.report?.recommendations || [],
            }));
            break;
          case "error":
            updateAgent(m => ({
              ...m,
              error: event.message,
              errorKey: undefined,
              errorParams: undefined,
              canResynthesize: Boolean(m.steps?.length),
            }));
            break;
          case "done":
            updateAgent(m => {
              const missingAnswer = !event.answer_present || !m.content.trim();
              const normalized = normalizeAssistantContent(m.content, locale);
              const nextSuggestions = event.followup_suggestions?.length
                ? event.followup_suggestions
                : normalized.followupSuggestions.length
                  ? normalized.followupSuggestions
                  : m.followupSuggestions;
              const nextQuestions = event.followup_questions?.length
                ? event.followup_questions
                : normalized.followupQuestions.length
                  ? normalized.followupQuestions
                  : m.followupQuestions;
              return {
                ...m,
                turnId: event.turn_id,
                finalStatus: event.final_status,
                streamStatus: undefined,
                streamStatusKey: undefined,
                streamStatusParams: undefined,
                // Keep the model payload raw; MessageBubble applies only the
                // client-generated wrapper normalization for the active locale.
                content: missingAnswer ? "" : m.content,
                contentKey: missingAnswer ? "chat.summaryMissing" : undefined,
                contentParams: undefined,
                error: missingAnswer ? undefined : m.error,
                errorKey: missingAnswer ? "chat.serverSummaryMissing" : m.errorKey,
                errorParams: missingAnswer ? undefined : m.errorParams,
                canResynthesize: missingAnswer || event.final_status === "partial" || event.final_status === "failed",
                followupQuestions: nextQuestions,
                followupSuggestions: nextSuggestions,
              };
            });
            setIsStreaming(false);
            activeAgentMessageIdRef.current = null;
            activeTurnIdRef.current = null;
            refreshSessionList().catch(() => undefined);
            if (event.final_status !== "awaiting_clarification") {
              setPendingClarificationTurnId(undefined);
            }
            break;
        }
      },
      () => setIsStreaming(false),
      (err, afterEventId) => {
        updateAgent(m => ({
          ...m,
          streamStatus: undefined,
          streamStatusKey: undefined,
          streamStatusParams: undefined,
          error: err.message,
          errorKey: "chat.streamError",
          errorParams: { message: err.message },
          content: m.content || "",
          contentKey: m.content ? undefined : "chat.streamInterrupted",
          contentParams: undefined,
          canResynthesize: Boolean(m.steps?.length && m.turnId),
        }));
        setIsStreaming(false);
        activeAgentMessageIdRef.current = null;
        const recoverTurnId = activeTurnIdRef.current;
        if (recoverTurnId) {
          const generation = sessionSwitchRequestRef.current;
          const valid = () => generation === sessionSwitchRequestRef.current && activeSessionId === currentId.current;
          const recover = async () => {
            const detail = await fetchSessionPage(activeSessionId);
            if (valid()) restore(detail, activeSessionId);
          };
          void fetchTask(recoverTurnId).then(task => {
            if (!valid()) return;
            if (["completed", "partial", "failed", "cancelled", "interrupted"].includes(task.status)) {
              return recover();
            }
            recovery.current = streamTaskEvents(recoverTurnId, stored => {
              const payload = stored.payload;
              if ("type" in payload && payload.type === "done") {
                if (valid()) void recover().catch(e => valid() && setError({raw:String(e)}));
              }
            }, afterEventId);
          }).catch(() => undefined);
        }
      },
      effectiveReplyToTurnId,
    );
    abortRef.current = controller;
  };

  const handleStopStreaming = () => {
    abortRef.current?.abort();
    const agentId = activeAgentMessageIdRef.current;
    if (agentId) {
      setMessages(prev => prev.map(message => message.id === agentId ? {
        ...message,
        finalStatus: "cancelled",
        streamStatus: undefined,
        streamStatusKey: undefined,
        streamStatusParams: undefined,
        content: message.content || "",
        contentKey: message.content ? undefined : "chat.analysisStopped",
        contentParams: undefined,
        canResynthesize: Boolean(message.steps?.length && message.turnId),
      } : message));
    }
    activeAgentMessageIdRef.current = null;
    activeTurnIdRef.current = null;
    setIsStreaming(false);
  };

  const handleResynthesize = async (turnId: string) => {
    if (!activeSessionId || !llmConfigured || sessionBusy) return;
    try {
      const result = await resynthesizeTurn(activeSessionId, turnId, responseMode);
      setMessages(prev => prev.map(message => message.turnId === turnId && message.role === "assistant" ? {
        ...message,
        content: result.text,
        contentKey: undefined,
        contentParams: undefined,
        finalStatus: result.final_status,
        error: undefined,
        errorKey: undefined,
        errorParams: undefined,
        canResynthesize: result.final_status === "partial",
        followupSuggestions: result.followup_suggestions,
        followupQuestions: result.followup_questions,
      } : message));
    } catch (e) {
      setMessages(prev => prev.map(message => message.turnId === turnId ? {
        ...message,
        error: (e as Error).message,
        errorKey: "errors.resynthesize",
        errorParams: { message: (e as Error).message },
      } : message));
    }
  };

  const onReview = useCurrentHandler(handleQuickTool);
  const onRetry = useCurrentHandler((step: ToolStep) => handleQuickTool(step.tool, step.parameters || {}));
  const onFollowup = useCurrentHandler(handleSendMessage);
  const onResynthesize = useCurrentHandler(handleResynthesize);
  const activeSession = sessions.find(session => session.id === activeSessionId);
  const activeVersionId = activeSessionId ? activeSession?.dataset_version_id || "" : healthQuery.data?.dataset_snapshot?.version_id || "";
  const activeDataset = datasets.find(dataset => {
    const version = dataset.latest_version.id || dataset.latest_version.version_id;
    return dataset.id === activeSession?.bound_dataset_id || version === activeVersionId;
  });
  const datasetName = activeDataset?.name;
  const datasetLabel = datasetName && /^dataset_[a-f0-9]{24}$/i.test(datasetName)
    ? (en ? "Dataset" : "数据集") + " · " + datasetName.slice(-6) : datasetName;

  const refreshDatasetState = async (rebound = false) => {
    if (rebound) {
      recovery.current?.abort();
      ++sessionSwitchRequestRef.current;
      setToolFailure(undefined);
      setNotice("");
      setMessages(prev=>prev.map(m=>({...m,steps:m.steps?.map(step=>({...step,stale:true}))})));
    }
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: datasetKeys.all }),
      queryClient.invalidateQueries({ queryKey: sessionKeys.all }),
      queryClient.invalidateQueries({ queryKey: toolKeys.all }),
      queryClient.invalidateQueries({ queryKey: ["capabilities"] }),
      queryClient.invalidateQueries({ queryKey: providerKeys.health }),
    ]);
    if (rebound && activeSessionId === currentId.current) {
      const generation = sessionSwitchRequestRef.current;
      const detail = await fetchSessionPage(activeSessionId).catch(error=>{
        setFailedSession(activeSessionId);
        throw error;
      });
      if (generation !== sessionSwitchRequestRef.current) return;
      restore(detail, activeSessionId);
      queryClient.setQueryData(sessionKeys.detail(activeSessionId), detail);
    }
  };

  const choosePrompt = (prompt: string) => {
    setInputText(prompt);
    if (route !== "chat") navigate("chat");
  };

  const sessionContext = route === "chat" ? (
    <SessionTree sessions={sessions} activeId={activeSessionId} busy={sessionBusy} summary={dataSummary}
      dataset={datasetLabel} fullName={datasetName} onNew={handleNewSession} onSelect={handleSwitchSession}
      onRename={handleRenameSession} onDelete={handleDeleteSession} onManage={() => navigate("datasets")} />
  ) : undefined;

  return (
    <AppShell route={route} onNavigate={navigate} backendOnline={backendOnline}
      datasetLabel={datasetLabel || (dataSummary ? t("chat.patentCount", { count: dataSummary.total_patents.toLocaleString() }) : "")}
      llmLabel={llmConfigured ? connectedSnapshot?.name || selectedProfile?.name || "" : ""} taskRunning={isStreaming}
      error={renderAppError(error, locale, t)} onDismissError={() => setError(null)} context={sessionContext}>
      {(switching || summaryQuery.isFetching) && <div role="status" className="px-4 text-xs">{en ? "Updating…" : "正在更新…"}</div>}
      {failedSession && <button disabled={sessionBusy} className="p-2 text-blue-700" onClick={() => failedSession === "init" ? location.reload() : handleSwitchSession(failedSession,true)}>{en ? "Retry loading session" : "重新加载会话"}</button>}
      {route === "capabilities" && (toolFailure || notice) && <div role="status" className="p-2 space-x-4">
        {toolFailure ? localizeErrorMessage(toolFailure.error,locale) : notice}
        {toolFailure && <button className="text-blue-700" onClick={() => handleQuickTool(toolFailure.name,toolFailure.params)}>{en ? "Retry" : "重试"}</button>}
        <button className="text-blue-700" onClick={handleReturnToChat}>{en ? "View in chat" : "回到聊天页面"}</button>
      </div>}
      {route === "chat" && <section className="flex h-full min-w-0 flex-col">
        <div ref={scroller} className="flex-1 overflow-y-auto px-3 py-4 sm:px-6 sm:py-5" onScroll={event => {
          const el = event.currentTarget;
          followLatest.current = el.scrollHeight - el.clientHeight - el.scrollTop <= 48;
        }}>
          {isOverview ? (
            <div className="mx-auto max-w-[1200px]">
              <Overview summary={dataSummary} capabilities={capabilities} tools={toolsQuery.isSuccess ? availableTools : undefined}
                onPrompt={choosePrompt} onManage={() => navigate("datasets")} onTools={() => navigate("capabilities")} />
            </div>
          ) : <div className="mx-auto max-w-[1120px] space-y-4 pb-3">
            {(beforeId || windowStart > 0) && <button disabled={loadingOlder || sessionBusy} className="block mx-auto text-sm text-blue-700 disabled:opacity-50" onClick={loadOlder}>
              {en ? "Load earlier messages" : "加载更早的消息"}
            </button>}
            {messages.slice(windowStart, windowEnd).filter(msg => !msg.id.startsWith("welcome")).map(msg => <MessageBubble key={msg.id} message={msg} onReview={onReview} onRetry={onRetry} onFollowup={onFollowup} onResynthesize={onResynthesize} />)}
            {newer > 0 && <div className="flex justify-center gap-4 text-sm text-blue-700">
              <button onClick={() => changeWindow(Math.max(0, newer - windowSize))}>{en ? "Newer messages" : "查看较新的消息"}</button>
              <button onClick={() => changeWindow(0)}>{en ? "Latest messages" : "回到最新消息"}</button>
            </div>}
            <div ref={messagesEndRef} />
          </div>}
        </div>
        <Composer text={inputText} onText={setInputText} streaming={isStreaming}
          disabled={sessionBusy || !activeSessionId || backendOnline === false}
          placeholder={backendOnline === false ? t("chat.placeholder.backendOffline") : !llmConfigured ? t("chat.placeholder.llmMissing") : !dataSummary ? t("chat.placeholder.datasetMissing") : t("chat.placeholder.input")}
          dataVersion={t("chat.dataVersion", { dataset: datasetLabel || t("chat.defaultDataset"), version: activeVersionId ? activeVersionId.slice(-8) : t("chat.unbound") })}
          mode={responseMode} onToggleMode={() => setResponseMode(responseMode === "detailed" ? "concise" : "detailed")}
          onNavigate={navigate} onStop={handleStopStreaming} onSend={() => handleSendMessage()}
          onRetry={lastUserQuery ? () => handleSendMessage(lastUserQuery) : undefined} />
      </section>}
      {route === "datasets" && <DatasetsPage busy={sessionBusy} onBinding={setMutating} datasets={datasets} activeSessionId={activeSessionId} activeVersionId={activeVersionId} activeDatasetId={activeSession?.bound_dataset_id} onChanged={refreshDatasetState} onError={message => setError({ raw: message })} />}
      {route === "capabilities" && <CapabilitiesPage capabilities={capabilities} tools={availableTools} searchStatus={searchStatusQuery.data} loadingTool={quickToolLoading} isStreaming={sessionBusy || summaryQuery.isPending} onPrompt={choosePrompt} onRun={handleQuickTool} />}
      {route === "reports" && <ReportsPage sessionName={activeSession?.name} activeSessionId={sessionBusy ? "" : activeSessionId} onError={message => setError({ raw: message })} />}
      {route === "settings" && <SettingsPage skipPrompt={skipQuickToolChatPrompt} onSkipPrompt={handleQuickToolPromptPreference} profile={selectedProfile} connected={llmConfigured} onOpen={() => setShowAdvancedLLM(true)} onDisconnect={handleDisconnectLLM} />}
      <QuickToolReturnPrompt
        open={showQuickToolChatPrompt}
        dontRemind={skipQuickToolChatPrompt}
        onDontRemindChange={handleQuickToolPromptPreference}
        onStay={() => setShowQuickToolChatPrompt(false)}
        onReturnToChat={handleReturnToChat}
      />
      <LLMAdvancedSettings
        open={showAdvancedLLM}
        profiles={providerProfiles}
        isStreaming={isStreaming}
        onClose={() => setShowAdvancedLLM(false)}
        onRefresh={refreshProviderProfiles}
        onConnected={profile => {
          void refreshProviderProfiles();
        }}
      />
    </AppShell>
  );
}
