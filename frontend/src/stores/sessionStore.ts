import { create } from 'zustand';
import {
  compactSessionApi,
  createSessionApi,
  deleteSessionApi,
  forkSessionApi,
  getEventsPageApi,
  getPromptViewApi,
  getSessionDetailApi,
  interruptSessionApi,
  listSessionsApi,
  rollbackSessionApi,
} from '@/api/client';
import {
  streamReconnectSession,
  streamSendMessage,
  streamSubmitApproval,
} from '@/api/sse';
import { inferModelProfile, mergeSortedEvents } from '@/core/eventProjector';
import { StreamBatcher } from '@/core/streamBatcher';
import type {
  CompactResponse,
  ExecutionMode,
  GoalContractPayload,
  SessionCreate,
  SessionDetailOut,
  SessionOut,
  StructuredPromptViewOut,
} from '@/types/api';
import type { SessionEvent, UserAttachment } from '@/types/events';
import type { ModelParamOverrides, ReasoningEffort } from '@/types/ui';
import { useAuthStore } from './authStore';
import { useProjectStore } from './projectStore';
import { useUiStore } from './uiStore';

const DEFAULT_GOAL_CONTRACT: GoalContractPayload = {
  objective: '',
  acceptance_criteria: [],
  max_steps: 25,
  max_cost_usd: 1.0,
  max_consecutive_errors: 3,
};

interface SessionState {
  sessions: SessionOut[];
  searchQuery: string;
  activeSessionId: string | null;
  activeSessionDetail: SessionDetailOut | null;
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
  selectedApiKeyId: string | null;
  reasoningEffort: ReasoningEffort;
  modelOverrides: ModelParamOverrides;
  goalContract: GoalContractPayload;

  setSearchQuery: (q: string) => void;
  setComposerDraft: (text: string) => void;
  addPendingAttachment: (att: UserAttachment) => void;
  removePendingAttachment: (pathOrName: string) => void;
  setSelectedApiKeyId: (id: string | null) => void;
  setReasoningEffort: (effort: ReasoningEffort) => void;
  setModelOverrides: (patch: Partial<ModelParamOverrides>) => void;
  resetModelOverrides: () => void;
  setGoalContract: (patch: Partial<GoalContractPayload>) => void;

  fetchSessions: (projectId: string, q?: string) => Promise<SessionOut[]>;
  selectSession: (sessionId: string | null) => Promise<void>;
  createSession: (payload: SessionCreate) => Promise<SessionOut>;
  deleteSession: (sessionId: string) => Promise<void>;

  sendMessage: (content: string) => Promise<void>;
  interruptActiveTurn: () => Promise<void>;
  submitApproval: (callId: string, approved: boolean, reason?: string) => Promise<void>;
  forkAtSeq: (atSeq: number) => Promise<SessionOut | null>;
  rollbackLastTurn: () => Promise<void>;
  compactSession: (keepHint?: string) => Promise<CompactResponse | null>;
  loadOlderEvents: () => Promise<void>;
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

export const useSessionStore = create<SessionState>((set, get) => {
  const createSessionBatcher = (sessionId: string) => {
    if (activeBatcher) {
      activeBatcher.dispose();
    }
    activeBatcher = new StreamBatcher<SessionEvent>((batch) => {
      if (get().activeSessionId !== sessionId) return;
      let shouldPulseInspector = false;
      let goalJustCompleted = false;
      for (const ev of batch) {
        if (ev.type === 'context/injected' || ev.type === 'compaction/summary') {
          shouldPulseInspector = true;
        }
        if (
          ev.type === 'tool/result' &&
          ev.data.name === 'complete_goal' &&
          !ev.data.is_error
        ) {
          goalJustCompleted = true;
        }
      }
      if (shouldPulseInspector) {
        useUiStore.getState().triggerInspectorPulse();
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

  const finalizeAfterStream = async (sessionId: string) => {
    activeBatcher?.flushNow();
    activeBatcher?.dispose();
    activeBatcher = null;
    activeAbortController = null;

    if (get().activeSessionId !== sessionId) {
      set({ isStreaming: false, reconnectingAttempt: 0 });
      return;
    }

    set({ isStreaming: false, reconnectingAttempt: 0 });
    const detail = await getSessionDetailApi(sessionId).catch(() => null);
    if (detail && get().activeSessionId === sessionId) {
      set({ activeSessionDetail: detail });
      void get().fetchSessions(detail.project_id, get().searchQuery || undefined);
      void useProjectStore.getState().fetchFiles(detail.project_id);
    }
    void get().refreshPromptView(sessionId);
    void useAuthStore.getState().refreshQuota();
  };

  return {
    sessions: [],
    searchQuery: '',
    activeSessionId: null,
    activeSessionDetail: null,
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
    selectedApiKeyId: null,
    reasoningEffort: 'medium',
    modelOverrides: {},
    goalContract: { ...DEFAULT_GOAL_CONTRACT },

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
    setSelectedApiKeyId: (id) => set({ selectedApiKeyId: id }),
    setReasoningEffort: (effort) => set({ reasoningEffort: effort }),
    setModelOverrides: (patch) =>
      set((s) => ({ modelOverrides: { ...s.modelOverrides, ...patch } })),
    resetModelOverrides: () => set({ modelOverrides: {} }),
    setGoalContract: (patch) =>
      set((s) => ({ goalContract: { ...s.goalContract, ...patch } })),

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
        set({
          activeSessionId: null,
          activeSessionDetail: null,
          events: [],
          eventsHasMore: false,
          eventsNextBefore: null,
          eventsTotalCount: 0,
          promptView: null,
          isStreaming: false,
          reconnectingAttempt: 0,
          streamError: null,
        });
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
          getEventsPageApi(sessionId, { limit: 200 }),
        ]);

        if (get().activeSessionId !== sessionId) return;

        const mode = (detail.mode as ExecutionMode) || 'standard';
        useUiStore.getState().setMode(mode);

        // Restore persisted goal_contract and model overrides if present on session.
        const rawOverrides = detail.model_overrides_json ?? {};
        const restoredContract =
          typeof rawOverrides.goal_contract === 'object' && rawOverrides.goal_contract !== null
            ? {
                ...DEFAULT_GOAL_CONTRACT,
                ...(rawOverrides.goal_contract as Partial<GoalContractPayload>),
              }
            : { ...DEFAULT_GOAL_CONTRACT };
        const restoredModelOverrides: ModelParamOverrides = {};
        if (typeof rawOverrides.temperature === 'number') {
          restoredModelOverrides.temperature = rawOverrides.temperature;
        }
        if (typeof rawOverrides.max_tokens === 'number') {
          restoredModelOverrides.max_tokens = rawOverrides.max_tokens;
        }

        set({
          activeSessionDetail: detail,
          events: mergeSortedEvents([], page.events),
          eventsHasMore: page.has_more,
          eventsNextBefore: page.next_before,
          eventsTotalCount: page.total_count,
          goalContract: restoredContract,
          modelOverrides: restoredModelOverrides,
          loadingSession: false,
        });

        void get().refreshPromptView(sessionId);

        // If backend reports the session is still actively running, seamlessly attach SSE via after_seq.
        if (detail.status === 'running') {
          const latestSeq =
            page.events.length > 0 ? (page.events[page.events.length - 1]?.seq ?? -1) : -1;
          const controller = new AbortController();
          activeAbortController = controller;
          const batcher = createSessionBatcher(sessionId);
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
                  streamError: err instanceof Error ? err.message : 'SSE 重连失败',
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
      const created = await createSessionApi(payload);
      set((s) => ({
        sessions: [created, ...s.sessions.filter((x) => x.id !== created.id)],
      }));
      await get().selectSession(created.id);
      return created;
    },

    deleteSession: async (sessionId) => {
      await deleteSessionApi(sessionId);
      const wasActive = get().activeSessionId === sessionId;
      const remaining = get().sessions.filter((s) => s.id !== sessionId);
      set({ sessions: remaining });
      if (wasActive) {
        await get().selectSession(remaining[0]?.id ?? null);
      }
    },

    sendMessage: async (content) => {
      const trimmed = content.trim();
      const sessionId = get().activeSessionId;
      if (!trimmed || !sessionId || get().isStreaming) return;

      stopStreamInfrastructure();
      const controller = new AbortController();
      activeAbortController = controller;
      const batcher = createSessionBatcher(sessionId);

      const currentEvents = get().events;
      const afterSeq =
        currentEvents.length > 0 ? (currentEvents[currentEvents.length - 1]?.seq ?? -1) : -1;

      const attachments = get().pendingAttachments;
      const selectedApiKeyId = get().selectedApiKeyId;
      const activeMode = useUiStore.getState().mode;
      const { modelOverrides, reasoningEffort, goalContract } = get();

      // Build clean model_overrides payload
      const overridesPayload: Record<string, unknown> = {};
      if (modelOverrides.temperature !== undefined) {
        overridesPayload.temperature = modelOverrides.temperature;
      }
      if (modelOverrides.max_tokens !== undefined) {
        overridesPayload.max_tokens = modelOverrides.max_tokens;
      }
      const activeApiKeys = useAuthStore.getState().apiKeys;
      const resolvedKey =
        activeApiKeys.find((k) => k.id === selectedApiKeyId) ??
        activeApiKeys.find((k) => k.is_active);
      if (inferModelProfile(resolvedKey?.default_model).supportsReasoning) {
        overridesPayload.reasoning_effort = reasoningEffort;
      }

      const goalContractPayload: GoalContractPayload | undefined =
        activeMode === 'goal'
          ? {
              ...goalContract,
              objective: goalContract.objective.trim() || trimmed.slice(0, 200),
            }
          : undefined;

      set({
        isStreaming: true,
        reconnectingAttempt: 0,
        streamError: null,
        composerDraft: '',
        pendingAttachments: [],
      });

      try {
        await streamSendMessage(
          sessionId,
          {
            content: trimmed,
            attachments: attachments.length > 0 ? attachments : undefined,
            mode: activeMode,
            model_overrides:
              Object.keys(overridesPayload).length > 0 ? overridesPayload : undefined,
            api_key_id: selectedApiKeyId ?? undefined,
            goal_contract: goalContractPayload,
          },
          afterSeq,
          {
            onEvent: (ev) => batcher.push(ev),
            onReconnect: (attempt) => set({ reconnectingAttempt: attempt }),
          },
          controller.signal,
        );
      } catch (err) {
        const msg = err instanceof Error ? err.message : '发送消息失败';
        set({ streamError: msg, composerDraft: trimmed });
        useUiStore.getState().showToast(msg, 'error');
      } finally {
        await finalizeAfterStream(sessionId);
      }
    },

    interruptActiveTurn: async () => {
      const sessionId = get().activeSessionId;
      if (!sessionId) return;
      try {
        await interruptSessionApi(sessionId);
        useUiStore.getState().showToast('已发送协作式中断信号', 'info');
      } catch (err) {
        const msg = err instanceof Error ? err.message : '中断失败';
        useUiStore.getState().showToast(msg, 'error');
      }
    },

    submitApproval: async (callId, approved, reason = '') => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming) return;

      stopStreamInfrastructure();
      const controller = new AbortController();
      activeAbortController = controller;
      const batcher = createSessionBatcher(sessionId);
      const currentEvents = get().events;
      const afterSeq =
        currentEvents.length > 0 ? (currentEvents[currentEvents.length - 1]?.seq ?? -1) : -1;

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
        const msg = err instanceof Error ? err.message : '审批提交失败';
        set({ streamError: msg });
        useUiStore.getState().showToast(msg, 'error');
      } finally {
        await finalizeAfterStream(sessionId);
      }
    },

    forkAtSeq: async (atSeq) => {
      const sessionId = get().activeSessionId;
      if (!sessionId) return null;
      try {
        const forked = await forkSessionApi(sessionId, atSeq);
        set((s) => ({
          sessions: [forked, ...s.sessions.filter((x) => x.id !== forked.id)],
        }));
        useUiStore.getState().showToast(`已从 #${atSeq} 创建分支会话`, 'success');
        await get().selectSession(forked.id);
        return forked;
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Fork 分支失败';
        useUiStore.getState().showToast(msg, 'error');
        return null;
      }
    },

    rollbackLastTurn: async () => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming) return;
      try {
        const res = await rollbackSessionApi(sessionId);
        const [detail, page] = await Promise.all([
          getSessionDetailApi(sessionId),
          getEventsPageApi(sessionId, { limit: 200 }),
        ]);
        set({
          activeSessionDetail: detail,
          events: mergeSortedEvents([], page.events),
          eventsHasMore: page.has_more,
          eventsNextBefore: page.next_before,
          eventsTotalCount: page.total_count,
          composerDraft: res.restored_user_text,
        });
        void get().refreshPromptView(sessionId);
        useUiStore.getState().showToast(`已撤回至 #${res.reverted_to_seq}，原提问已回填`, 'info');
      } catch (err) {
        const msg = err instanceof Error ? err.message : '撤回上轮失败';
        useUiStore.getState().showToast(msg, 'error');
      }
    },

    compactSession: async (keepHint = '') => {
      const sessionId = get().activeSessionId;
      if (!sessionId || get().isStreaming || get().compacting) return null;
      set({ compacting: true });
      try {
        const res = await compactSessionApi(sessionId, {
          keep_hint: keepHint.trim(),
          api_key_id: get().selectedApiKeyId ?? undefined,
        });
        const [detail, page] = await Promise.all([
          getSessionDetailApi(sessionId),
          getEventsPageApi(sessionId, { limit: 200 }),
        ]);
        set({
          compacting: false,
          activeSessionDetail: detail,
          events: mergeSortedEvents([], page.events),
          eventsHasMore: page.has_more,
          eventsNextBefore: page.next_before,
          eventsTotalCount: page.total_count,
        });
        void get().refreshPromptView(sessionId);
        if (res.compacted) {
          useUiStore.getState().triggerInspectorPulse();
          useUiStore
            .getState()
            .showToast(
              `上下文已压缩（${res.tier.toUpperCase()}，预计节省 ${res.estimated_saved_tokens} tok）`,
              'success',
            );
        } else {
          useUiStore.getState().showToast('当前历史较短，暂无需触发压缩', 'info');
        }
        return res;
      } catch (err) {
        set({ compacting: false });
        const msg = err instanceof Error ? err.message : '手动压缩失败';
        useUiStore.getState().showToast(msg, 'error');
        return null;
      }
    },

    loadOlderEvents: async () => {
      const { activeSessionId, eventsNextBefore, eventsHasMore, loadingOlderEvents } = get();
      if (!activeSessionId || !eventsHasMore || eventsNextBefore === null || loadingOlderEvents) {
        return;
      }
      set({ loadingOlderEvents: true });
      try {
        const page = await getEventsPageApi(activeSessionId, {
          before: eventsNextBefore,
          limit: 100,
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

    refreshPromptView: async (sessionId) => {
      const sid = sessionId ?? get().activeSessionId;
      if (!sid) return;
      set({ loadingPromptView: true });
      try {
        const view = await getPromptViewApi(sid);
        if (get().activeSessionId === sid) {
          set({ promptView: view, loadingPromptView: false });
        }
      } catch {
        if (get().activeSessionId === sid) {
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
        events: [],
        eventsHasMore: false,
        eventsNextBefore: null,
        eventsTotalCount: 0,
        promptView: null,
        isStreaming: false,
        compacting: false,
        reconnectingAttempt: 0,
        streamError: null,
        composerDraft: '',
        pendingAttachments: [],
        modelOverrides: {},
        goalContract: { ...DEFAULT_GOAL_CONTRACT },
      });
    },
  };
});
