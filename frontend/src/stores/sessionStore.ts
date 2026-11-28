import { create } from 'zustand';
import {
  compactSessionApi,
  createSessionApi,
  deleteSessionApi,
  duplicateSessionApi,
  forkSessionApi,
  getPromptViewApi,
  getSessionDetailApi,
  getSessionMessagesApi,
  getSessionStatusApi,
  interruptSessionApi,
  listSessionTurnsApi,
  listSessionsApi,
  markSessionReadApi,
  rollbackSessionApi,
  updateSessionApi,
} from '@/api/client';
import {
  streamQuickStartSession,
  streamReconnectSession,
  streamSendMessage,
  streamSubmitApproval,
} from '@/api/sse';
import { mergeSortedEvents } from '@/core/eventProjector';
import { StreamBatcher } from '@/core/streamBatcher';
import type {
  CompactResponse,
  ExecutionMode,
  GoalContractPayload,
  QuickStartRequest,
  SendMessageRequest,
  SessionCreate,
  SessionDetailOut,
  SessionOut,
  SessionStatusOut,
  SessionUpdate,
  StructuredPromptViewOut,
  ThinkingEffort,
  TurnSummaryOut,
} from '@/types/api';
import type { SessionEvent, UserAttachment } from '@/types/events';
import type { ModelParamOverrides, ReasoningEffort } from '@/types/ui';
import { useAuthStore } from './authStore';
import { useProjectStore } from './projectStore';
import { useUiStore } from './uiStore';

const DEFAULT_GOAL_CONTRACT: GoalContractPayload = {
  objective: '',
  acceptance_criteria: [],
  max_steps: 20,
  max_cost_usd: 1.0,
  max_consecutive_errors: 3,
};

interface SessionState {
  sessions: SessionOut[];
  searchQuery: string;
  activeSessionId: string | null;
  activeSessionDetail: SessionDetailOut | null;
  sessionStatus: SessionStatusOut | null;
  turnsSummary: TurnSummaryOut[];
  events: SessionEvent[];
  eventsHasMore: boolean;
  eventsNextBefore: number | null;
  eventsTotalCount: number;
  loadingSessions: boolean;
  loadingSession: boolean;
  loadingOlderEvents: boolean;

  promptView: StructuredPromptViewOut | null;
  loadingPromptView: boolean;

  isStreaming: boolean;
  compacting: boolean;
  reconnectingAttempt: number;
  streamError: string | null;

  composerDraft: string;
  pendingAttachments: UserAttachment[];
  selectedProviderId: string;
  selectedModelId: string;
  thinkingEffort: ThinkingEffort;
  goalContract: GoalContractPayload;

  /* Legacy fields retained during transitional compilation */
  selectedApiKeyId: string | null;
  reasoningEffort: ReasoningEffort;
  modelOverrides: ModelParamOverrides;

  setSearchQuery: (q: string) => void;
  setComposerDraft: (text: string) => void;
  addPendingAttachment: (att: UserAttachment) => void;
  removePendingAttachment: (pathOrName: string) => void;
  setSelectedModel: (providerId: string, modelId: string) => void;
  setThinkingEffort: (effort: ThinkingEffort) => void;
  setGoalContract: (patch: Partial<GoalContractPayload>) => void;

  /* Legacy setters retained during transitional compilation */
  setSelectedApiKeyId: (id: string | null) => void;
  setReasoningEffort: (effort: ReasoningEffort) => void;
  setModelOverrides: (patch: Partial<ModelParamOverrides>) => void;
  resetModelOverrides: () => void;

  enterWelcomeMode: () => void;
  fetchSessions: (projectId: string, q?: string) => Promise<SessionOut[]>;
  selectSession: (sessionId: string | null) => Promise<void>;
  createSession: (payload: SessionCreate) => Promise<SessionOut>;
  updateSessionMeta: (sessionId: string, payload: SessionUpdate) => Promise<SessionOut>;
  duplicateSession: (sessionId: string, title?: string) => Promise<SessionOut>;
  markSessionRead: (sessionId: string) => Promise<void>;
  deleteSession: (sessionId: string) => Promise<void>;

  sendMessage: (
    content: string,
    opts?: { projectId?: string | null; modeOverride?: ExecutionMode },
  ) => Promise<void>;
  interruptActiveTurn: () => Promise<void>;
  submitApproval: (callId: string, approved: boolean, reason?: string) => Promise<void>;
  forkAtSeq: (atSeq: number) => Promise<SessionOut | null>;
  rollbackLastTurn: () => Promise<void>;
  compactSession: (keepHint?: string) => Promise<CompactResponse | null>;
  loadOlderEvents: () => Promise<void>;
  refreshSessionStatus: (sessionId?: string) => Promise<SessionStatusOut | null>;
  refreshTurnsSummary: (sessionId?: string) => Promise<TurnSummaryOut[]>;
  refreshPromptView: (sessionId?: string) => Promise<void>;
  abortActiveStream: () => void;
  reset: () => void;
}

let activeAbortController: AbortController | null = null;
let activeBatcher: StreamBatcher<SessionEvent> | null = null;

function stopStreamInfrastructure(): void {
  if (activeAbortController) {
    activeAbortController.abort();
    activeAbortController = null;
  }
  if (activeBatcher) {
    activeBatcher.flushNow();
    activeBatcher.dispose();
    activeBatcher = null;
  }
}

function resolveDefaultSelection(): {
  providerId: string;
  modelId: string;
  thinkingEffort: ThinkingEffort;
} {
  const { user, providers } = useAuthStore.getState();
  const prefs = user?.preferences;
  const preferredProviderId = prefs?.default_provider_id || 'platform';
  const provider =
    providers.find((p) => p.id === preferredProviderId && p.is_active) ??
    providers.find((p) => p.is_builtin) ??
    providers[0];
  const providerId = provider?.id ?? 'platform';
  const preferredModel = prefs?.default_model_id || '';
  const modelId =
    preferredModel && (!provider || provider.enabled_models.length === 0 || provider.enabled_models.includes(preferredModel))
      ? preferredModel
      : provider?.enabled_models[0] ?? '';
  const effort = prefs?.default_thinking_effort ?? 'medium';
  return { providerId, modelId, thinkingEffort: effort };
}

export const useSessionStore = create<SessionState>((set, get) => {
  const createSessionBatcher = (getTargetSessionId: () => string | null) => {
    if (activeBatcher) {
      activeBatcher.dispose();
    }
    activeBatcher = new StreamBatcher<SessionEvent>((batch) => {
      const expected = getTargetSessionId();
      if (expected && get().activeSessionId && get().activeSessionId !== expected) return;

      let goalJustCompleted = false;
      for (const ev of batch) {
        if (ev.type === 'mode/changed') {
          const nextMode = ev.data.to_mode;
          if (nextMode === 'standard' || nextMode === 'plan' || nextMode === 'goal') {
            useUiStore.getState().setMode(nextMode);
          }
        }
        if (
          ev.type === 'tool/result' &&
          ev.data.name === 'complete_goal' &&
          !ev.data.is_error
        ) {
          goalJustCompleted = true;
        }
      }
      if (goalJustCompleted) {
        useUiStore.getState().triggerGoalCompletedAura();
      }
      set((s) => ({
        events: mergeSortedEvents(s.events, batch),
        eventsTotalCount: Math.max(s.eventsTotalCount, s.events.length + batch.length),
      }));
    });
    return activeBatcher;
  };

  const finalizeAfterStream = async (sessionId: string | null) => {
    activeBatcher?.flushNow();
    activeBatcher?.dispose();
    activeBatcher = null;
    activeAbortController = null;

    if (!sessionId || get().activeSessionId !== sessionId) {
      set({ isStreaming: false, reconnectingAttempt: 0 });
      void useProjectStore.getState().fetchProjectTree();
      return;
    }

    set({ isStreaming: false, reconnectingAttempt: 0 });
    const detail = await getSessionDetailApi(sessionId).catch(() => null);
    if (detail && get().activeSessionId === sessionId) {
      set({ activeSessionDetail: detail });
      useProjectStore.getState().upsertSessionInTree(detail);
      void useProjectStore.getState().fetchFiles(detail.project_id);
      if (detail.has_unread) {
        void get().markSessionRead(sessionId);
      }
    }
    void get().refreshSessionStatus(sessionId);
    void get().refreshTurnsSummary(sessionId);
    void useAuthStore.getState().refreshQuota();
  };

  return {
    sessions: [],
    searchQuery: '',
    activeSessionId: null,
    activeSessionDetail: null,
    sessionStatus: null,
    turnsSummary: [],
    events: [],
    eventsHasMore: false,
    eventsNextBefore: null,
    eventsTotalCount: 0,
    loadingSessions: false,
    loadingSession: false,
    loadingOlderEvents: false,

    promptView: null,
    loadingPromptView: false,

    isStreaming: false,
    compacting: false,
    reconnectingAttempt: 0,
    streamError: null,

    composerDraft: '',
    pendingAttachments: [],
    selectedProviderId: 'platform',
    selectedModelId: '',
    thinkingEffort: 'medium',
    goalContract: { ...DEFAULT_GOAL_CONTRACT },

    selectedApiKeyId: null,
    reasoningEffort: 'medium',
    modelOverrides: {},

    setSearchQuery: (q) => set({ searchQuery: q }),
    setComposerDraft: (text) => set({ composerDraft: text }),
    addPendingAttachment: (att) =>
      set((s) => ({
        pendingAttachments: [...s.pendingAttachments, att],
      })),
    removePendingAttachment: (pathOrName) =>
      set((s) => ({
        pendingAttachments: s.pendingAttachments.filter(
          (a) => (a.path ?? a.name) !== pathOrName,
        ),
      })),

    setSelectedModel: (providerId, modelId) => {
      set({ selectedProviderId: providerId, selectedModelId: modelId });
      const activeId = get().activeSessionId;
      if (activeId) {
        void updateSessionApi(activeId, {
          provider_id: providerId,
          model_id: modelId,
        })
          .then((updated) => {
            useProjectStore.getState().upsertSessionInTree(updated);
          })
          .catch(() => undefined);
      }
    },

    setThinkingEffort: (effort) => {
      set({
        thinkingEffort: effort,
        reasoningEffort: effort === 'off' ? 'low' : effort,
      });
      const activeId = get().activeSessionId;
      if (activeId) {
        void updateSessionApi(activeId, { thinking_effort: effort })
          .then((updated) => {
            useProjectStore.getState().upsertSessionInTree(updated);
          })
          .catch(() => undefined);
      }
    },

    setGoalContract: (patch) =>
      set((s) => ({ goalContract: { ...s.goalContract, ...patch } })),

    setSelectedApiKeyId: (id) => set({ selectedApiKeyId: id }),
    setReasoningEffort: (effort) => get().setThinkingEffort(effort),
    setModelOverrides: (patch) =>
      set((s) => ({ modelOverrides: { ...s.modelOverrides, ...patch } })),
    resetModelOverrides: () => set({ modelOverrides: {} }),

    enterWelcomeMode: () => {
      stopStreamInfrastructure();
      const defaults = resolveDefaultSelection();
      useUiStore.getState().setMode('standard');
      set({
        activeSessionId: null,
        activeSessionDetail: null,
        sessionStatus: null,
        turnsSummary: [],
        events: [],
        eventsHasMore: false,
        eventsNextBefore: null,
        eventsTotalCount: 0,
        promptView: null,
        isStreaming: false,
        loadingSession: false,
        reconnectingAttempt: 0,
        streamError: null,
        selectedProviderId: defaults.providerId,
        selectedModelId: defaults.modelId,
        thinkingEffort: defaults.thinkingEffort,
      });
    },

    fetchSessions: async (projectId, q) => {
      set({ loadingSessions: true });
      try {
        const sessions = await listSessionsApi({
          project_id: projectId,
          q: q && q.trim() ? q.trim() : undefined,
        });
        set({ sessions, loadingSessions: false });
        return sessions;
      } catch {
        set({ loadingSessions: false });
        return [];
      }
    },

    selectSession: async (sessionId) => {
      stopStreamInfrastructure();
      if (!sessionId) {
        get().enterWelcomeMode();
        return;
      }

      set({
        activeSessionId: sessionId,
        loadingSession: true,
        streamError: null,
        isStreaming: false,
        reconnectingAttempt: 0,
      });

      try {
        const [detail, page] = await Promise.all([
          getSessionDetailApi(sessionId),
          getSessionMessagesApi(sessionId, { limit: 200 }),
        ]);

        if (get().activeSessionId !== sessionId) return;

        const mode = (detail.mode as ExecutionMode) || 'standard';
        useUiStore.getState().setMode(mode);
        useProjectStore.getState().selectProject(detail.project_id);

        const defaults = resolveDefaultSelection();
        const providerId = detail.provider_id || defaults.providerId;
        const modelId = detail.model_id || defaults.modelId;
        const effort: ThinkingEffort = detail.thinking_effort ?? defaults.thinkingEffort;

        const rawOverrides = detail.model_overrides_json ?? {};
        const restoredContract =
          typeof rawOverrides.goal_contract === 'object' && rawOverrides.goal_contract !== null
            ? {
                ...DEFAULT_GOAL_CONTRACT,
                ...(rawOverrides.goal_contract as Partial<GoalContractPayload>),
              }
            : { ...DEFAULT_GOAL_CONTRACT };

        set({
          activeSessionDetail: detail,
          events: mergeSortedEvents([], page.events),
          eventsHasMore: page.has_more,
          eventsNextBefore: page.next_before,
          eventsTotalCount: page.total_count,
          selectedProviderId: providerId,
          selectedModelId: modelId,
          thinkingEffort: effort,
          goalContract: restoredContract,
          loadingSession: false,
        });

        if (detail.has_unread || detail.task_state === 'unread') {
          void get().markSessionRead(sessionId);
        }

        void get().refreshSessionStatus(sessionId);
        void get().refreshTurnsSummary(sessionId);

        if (detail.status === 'running') {
          const latestSeq =
            page.events.length > 0 ? (page.events[page.events.length - 1]?.seq ?? -1) : -1;
          const controller = new AbortController();
          activeAbortController = controller;
          const batcher = createSessionBatcher(() => sessionId);
          set({ isStreaming: true, reconnectingAttempt: 0 });

          void streamReconnectSession(
            sessionId,
            latestSeq,
            {
              onEvent: (ev) => batcher.push(ev),
              onReconnect: (attempt) => set({ reconnectingAttempt: attempt }),
            },
            controller.signal,
          )
            .catch((err) => {
              if (get().activeSessionId === sessionId) {
                set({
                  streamError: err instanceof Error ? err.message : '流式连接中断',
                });
              }
            })
            .finally(() => {
              void finalizeAfterStream(sessionId);
            });
        }
      } catch (err) {
        if (get().activeSessionId === sessionId) {
          set({
            loadingSession: false,
            streamError: err instanceof Error ? err.message : '加载会话失败',
          });
        }
      }
    },

    createSession: async (payload) => {
      const defaults = resolveDefaultSelection();
      const created = await createSessionApi({
        ...payload,
        provider_id: payload.provider_id ?? get().selectedProviderId ?? defaults.providerId,
        model_id: payload.model_id ?? (get().selectedModelId || defaults.modelId || undefined),
        thinking_effort: payload.thinking_effort ?? get().thinkingEffort,
      });
      useProjectStore.getState().upsertSessionInTree(created);
      set((s) => ({ sessions: [created, ...s.sessions] }));
      await get().selectSession(created.id);
      return created;
    },

    updateSessionMeta: async (sessionId, payload) => {
      const updated = await updateSessionApi(sessionId, payload);
      useProjectStore.getState().upsertSessionInTree(updated);
      set((s) => ({
        sessions: s.sessions.map((item) => (item.id === sessionId ? updated : item)),
        activeSessionDetail:
          s.activeSessionDetail && s.activeSessionDetail.id === sessionId
            ? { ...s.activeSessionDetail, ...updated }
            : s.activeSessionDetail,
      }));
      return updated;
    },

    duplicateSession: async (sessionId, title) => {
      const duplicated = await duplicateSessionApi(sessionId, title ? { title } : {});
      useProjectStore.getState().upsertSessionInTree(duplicated);
      await get().selectSession(duplicated.id);
      useUiStore.getState().showToast(`已复制会话：${duplicated.title}`, 'success');
      return duplicated;
    },

    markSessionRead: async (sessionId) => {
      try {
        const updated = await markSessionReadApi(sessionId);
        useProjectStore.getState().upsertSessionInTree(updated);
        set((s) => ({
          activeSessionDetail:
            s.activeSessionDetail && s.activeSessionDetail.id === sessionId
              ? { ...s.activeSessionDetail, has_unread: false, task_state: updated.task_state }
              : s.activeSessionDetail,
        }));
      } catch {
        // Ignore non-fatal mark-read errors
      }
    },

    deleteSession: async (sessionId) => {
      const wasActive = get().activeSessionId === sessionId;
      if (wasActive) {
        stopStreamInfrastructure();
      }
      await deleteSessionApi(sessionId);
      useProjectStore.getState().removeSessionFromTree(sessionId);
      set((s) => ({
        sessions: s.sessions.filter((item) => item.id !== sessionId),
      }));
      if (wasActive) {
        get().enterWelcomeMode();
      }
    },

    sendMessage: async (content, opts) => {
      const trimmed = content.trim();
      if (!trimmed || get().isStreaming) return;

      const currentSessionId = get().activeSessionId;
      const mode = opts?.modeOverride ?? useUiStore.getState().mode;
      const attachments = get().pendingAttachments;
      const defaults = resolveDefaultSelection();
      const providerId = get().selectedProviderId || defaults.providerId;
      const modelId = get().selectedModelId || defaults.modelId;
      const effort = get().thinkingEffort;
      const goalContract = get().goalContract;

      const basePayload: SendMessageRequest = {
        content: trimmed,
        attachments: attachments.length > 0 ? attachments : undefined,
        mode,
        provider_id: providerId || 'platform',
        model_id: modelId || undefined,
        thinking_effort: effort,
        goal_contract:
          mode === 'goal'
            ? {
                ...goalContract,
                objective: goalContract.objective.trim() || trimmed,
              }
            : undefined,
      };

      const controller = new AbortController();
      activeAbortController = controller;

      set({
        composerDraft: '',
        pendingAttachments: [],
        isStreaming: true,
        reconnectingAttempt: 0,
        streamError: null,
      });

      // Welcome-page Quick-Start flow: auto-creates session in default folder and streams immediately.
      if (!currentSessionId) {
        let resolvedId: string | null = null;
        const batcher = createSessionBatcher(() => resolvedId);
        const quickPayload: QuickStartRequest = {
          ...basePayload,
          project_id: opts?.projectId || undefined,
        };

        try {
          await streamQuickStartSession(
            quickPayload,
            {
              onSessionResolved: ({ sessionId, projectId }) => {
                resolvedId = sessionId;
                set({ activeSessionId: sessionId });
                if (projectId) {
                  useProjectStore.getState().selectProject(projectId);
                }
                void useProjectStore.getState().fetchProjectTree(projectId);
              },
              onEvent: (ev) => {
                if (ev.type === 'session/start' && ev.data.session) {
                  const sess = ev.data.session as unknown as SessionOut;
                  if (sess.id) {
                    resolvedId = sess.id;
                    set({ activeSessionId: sess.id });
                    useProjectStore.getState().upsertSessionInTree(sess);
                  }
                }
                batcher.push(ev);
              },
              onReconnect: (attempt) => set({ reconnectingAttempt: attempt }),
            },
            controller.signal,
          );
        } catch (err) {
          const message = err instanceof Error ? err.message : '发送消息失败';
          set({ streamError: message });
          useUiStore.getState().showToast(message, 'error');
        } finally {
          await finalizeAfterStream(resolvedId ?? get().activeSessionId);
        }
        return;
      }

      // Existing session turn streaming
      const currentEvents = get().events;
      const afterSeq =
        currentEvents.length > 0 ? (currentEvents[currentEvents.length - 1]?.seq ?? -1) : -1;
      const batcher = createSessionBatcher(() => currentSessionId);

      // Optimistically show running dot in sidebar tree
      const detail = get().activeSessionDetail;
      if (detail) {
        useProjectStore.getState().upsertSessionInTree({
          ...detail,
          status: 'running',
          task_state: 'running',
        });
      }

      try {
        await streamSendMessage(
          currentSessionId,
          basePayload,
          afterSeq,
          {
            onEvent: (ev) => batcher.push(ev),
            onReconnect: (attempt) => set({ reconnectingAttempt: attempt }),
          },
          controller.signal,
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : '发送消息失败';
        set({ streamError: message });
        useUiStore.getState().showToast(message, 'error');
      } finally {
        await finalizeAfterStream(currentSessionId);
      }
    },

    interruptActiveTurn: async () => {
      const sessionId = get().activeSessionId;
      if (!sessionId) return;
      try {
        await interruptSessionApi(sessionId);
        useUiStore.getState().showToast('已请求停止生成', 'info');
      } catch (err) {
        const message = err instanceof Error ? err.message : '中断失败';
        useUiStore.getState().showToast(message, 'error');
      }
    },

    submitApproval: async (callId, approved, reason = '') => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming) return;

      const currentEvents = get().events;
      const afterSeq =
        currentEvents.length > 0 ? (currentEvents[currentEvents.length - 1]?.seq ?? -1) : -1;
      const controller = new AbortController();
      activeAbortController = controller;
      const batcher = createSessionBatcher(() => sessionId);

      set({ isStreaming: true, reconnectingAttempt: 0, streamError: null });

      try {
        await streamSubmitApproval(
          sessionId,
          callId,
          { approved, reason },
          afterSeq,
          {
            onEvent: (ev) => batcher.push(ev),
            onReconnect: (attempt) => set({ reconnectingAttempt: attempt }),
          },
          controller.signal,
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : '审批提交失败';
        set({ streamError: message });
        useUiStore.getState().showToast(message, 'error');
      } finally {
        await finalizeAfterStream(sessionId);
      }
    },

    forkAtSeq: async (atSeq) => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming) return null;
      try {
        const forked = await forkSessionApi(sessionId, atSeq);
        useProjectStore.getState().upsertSessionInTree(forked);
        await get().selectSession(forked.id);
        useUiStore.getState().showToast('已创建分支会话', 'success');
        return forked;
      } catch (err) {
        const message = err instanceof Error ? err.message : '派生分支失败';
        useUiStore.getState().showToast(message, 'error');
        return null;
      }
    },

    rollbackLastTurn: async () => {
      const sessionId = get().activeSessionId;
      if (!sessionId) return;
      try {
        await rollbackSessionApi(sessionId);
      } catch {
        useUiStore.getState().showToast('当前版本已停用回滚操作', 'info');
      }
    },

    compactSession: async (keepHint = '') => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming || get().compacting) return null;
      set({ compacting: true });
      try {
        const res = await compactSessionApi(sessionId, {
          keep_hint: keepHint.trim() || undefined,
          provider_id: get().selectedProviderId || undefined,
          model_id: get().selectedModelId || undefined,
        });
        const page = await getSessionMessagesApi(sessionId, { limit: 200 });
        if (get().activeSessionId === sessionId) {
          set({
            events: mergeSortedEvents([], page.events),
            eventsHasMore: page.has_more,
            eventsNextBefore: page.next_before,
            eventsTotalCount: page.total_count,
          });
          void get().refreshSessionStatus(sessionId);
        }
        if (res.compacted) {
          useUiStore
            .getState()
            .showToast(`已完成上下文压缩，预计节省 ~${res.estimated_saved_tokens} tokens`, 'success');
        } else {
          useUiStore.getState().showToast('当前上下文无需压缩', 'info');
        }
        return res;
      } catch (err) {
        const message = err instanceof Error ? err.message : '上下文压缩失败';
        useUiStore.getState().showToast(message, 'error');
        return null;
      } finally {
        set({ compacting: false });
      }
    },

    loadOlderEvents: async () => {
      const { activeSessionId, eventsHasMore, eventsNextBefore, loadingOlderEvents } = get();
      if (!activeSessionId || !eventsHasMore || eventsNextBefore === null || loadingOlderEvents) {
        return;
      }
      set({ loadingOlderEvents: true });
      try {
        const page = await getSessionMessagesApi(activeSessionId, {
          before: eventsNextBefore,
          limit: 200,
        });
        if (get().activeSessionId !== activeSessionId) return;
        set((s) => ({
          events: mergeSortedEvents(page.events, s.events),
          eventsHasMore: page.has_more,
          eventsNextBefore: page.next_before,
          eventsTotalCount: page.total_count,
          loadingOlderEvents: false,
        }));
      } catch {
        set({ loadingOlderEvents: false });
      }
    },

    refreshSessionStatus: async (targetSessionId) => {
      const sessionId = targetSessionId ?? get().activeSessionId;
      if (!sessionId) return null;
      try {
        const status = await getSessionStatusApi(sessionId);
        if (get().activeSessionId === sessionId) {
          set({ sessionStatus: status });
        }
        return status;
      } catch {
        return null;
      }
    },

    refreshTurnsSummary: async (targetSessionId) => {
      const sessionId = targetSessionId ?? get().activeSessionId;
      if (!sessionId) return [];
      try {
        const turns = await listSessionTurnsApi(sessionId);
        if (get().activeSessionId === sessionId) {
          set({ turnsSummary: turns });
        }
        return turns;
      } catch {
        return [];
      }
    },

    refreshPromptView: async (targetSessionId) => {
      const sessionId = targetSessionId ?? get().activeSessionId;
      if (!sessionId) return;
      set({ loadingPromptView: true });
      try {
        const view = await getPromptViewApi(sessionId);
        if (get().activeSessionId === sessionId) {
          set({ promptView: view, loadingPromptView: false });
        }
      } catch {
        if (get().activeSessionId === sessionId) {
          set({ loadingPromptView: false });
        }
      }
    },

    abortActiveStream: () => {
      stopStreamInfrastructure();
      set({ isStreaming: false, reconnectingAttempt: 0 });
    },

    reset: () => {
      stopStreamInfrastructure();
      set({
        sessions: [],
        searchQuery: '',
        activeSessionId: null,
        activeSessionDetail: null,
        sessionStatus: null,
        turnsSummary: [],
        events: [],
        eventsHasMore: false,
        eventsNextBefore: null,
        eventsTotalCount: 0,
        loadingSessions: false,
        loadingSession: false,
        loadingOlderEvents: false,
        promptView: null,
        loadingPromptView: false,
        isStreaming: false,
        compacting: false,
        reconnectingAttempt: 0,
        streamError: null,
        composerDraft: '',
        pendingAttachments: [],
        goalContract: { ...DEFAULT_GOAL_CONTRACT },
      });
    },
  };
});
