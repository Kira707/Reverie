import { useEffect, useMemo, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Composer } from '@/components/chat/Composer';
import { MessageStream } from '@/components/chat/MessageStream';
import { SlimHeader } from '@/components/chat/SlimHeader';
import { InspectorPanel } from '@/components/inspector/InspectorPanel';
import { EdgeAuraOverlay } from '@/components/layout/EdgeAuraOverlay';
import { ThreePaneShell } from '@/components/layout/ThreePaneShell';
import { ApiKeysByokModal } from '@/components/settings/ApiKeysByokModal';
import { NewProjectModal } from '@/components/settings/NewProjectModal';
import { KbModal } from '@/components/sidebar/KbModal';
import { ProjectSwitcher } from '@/components/sidebar/ProjectSwitcher';
import { QuotaFooter } from '@/components/sidebar/QuotaFooter';
import { SessionLineageTree } from '@/components/sidebar/SessionLineageTree';
import { projectSessionUiState } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { EdgeAuraState } from '@/types/ui';

export function WorkbenchPage() {
  const navigate = useNavigate();
  const { projectId: routeProjectId, sessionId: routeSessionId } = useParams<{
    projectId?: string;
    sessionId?: string;
  }>();

  const { logout } = useAuthStore();
  const {
    mode,
    previewAnchor,
    dismissedErrorAuraSeq,
    goalCompletedAuraActive,
    dismissErrorAura,
    requestComposerFocus,
    openFilePreview,
  } = useUiStore();
  const {
    projects,
    activeProjectId,
    filesByProject,
    kbCitationsCache,
    fetchProjects,
    fetchFiles,
    selectProject,
    reset: resetProjects,
  } = useProjectStore();
  const {
    sessions,
    activeSessionId,
    activeSessionDetail,
    events,
    eventsHasMore,
    eventsTotalCount,
    searchQuery,
    loadingSessions,
    loadingSession,
    loadingOlderEvents,
    promptView,
    loadingPromptView,
    isStreaming,
    reconnectingAttempt,
    streamError,
    goalContract,
    setSearchQuery,
    fetchSessions,
    selectSession,
    createSession,
    deleteSession,
    sendMessage,
    submitApproval,
    forkAtSeq,
    loadOlderEvents,
    refreshPromptView,
    reset: resetSessions,
  } = useSessionStore();

  const searchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Single-source-of-truth deterministic projection from SessionEvent[]
  const projected = useMemo(
    () =>
      projectSessionUiState(events, {
        contextWindow: promptView?.context_window,
        defaultModel:
          typeof activeSessionDetail?.model_overrides_json?.model === 'string'
            ? activeSessionDetail.model_overrides_json.model
            : undefined,
        initialGoalProgress: activeSessionDetail?.goal_progress ?? null,
      }),
    [
      events,
      promptView?.context_window,
      activeSessionDetail?.model_overrides_json,
      activeSessionDetail?.goal_progress,
    ],
  );

  // Compute 3-state static Edge Aura (0fps idle)
  const edgeAuraState: EdgeAuraState = useMemo(() => {
    if (projected.derivedStatus === 'awaiting_approval') {
      return 'awaiting_approval';
    }
    if (goalCompletedAuraActive) {
      return 'goal_completed';
    }
    if (projected.derivedStatus === 'error' && dismissedErrorAuraSeq !== projected.latestSeq) {
      return 'error';
    }
    return 'none';
  }, [
    projected.derivedStatus,
    projected.latestSeq,
    dismissedErrorAuraSeq,
    goalCompletedAuraActive,
  ]);

  // Dismiss error aura upon next user click or keystroke
  const handleCenterInteract = () => {
    if (edgeAuraState === 'error') {
      dismissErrorAura(projected.latestSeq);
    }
  };

  // Load projects on mount or route project change
  useEffect(() => {
    void fetchProjects(routeProjectId ?? null);
  }, [fetchProjects, routeProjectId]);

  // Sync sessions when activeProjectId changes
  useEffect(() => {
    if (!activeProjectId) return;
    void (async () => {
      const list = await fetchSessions(activeProjectId);
      if (routeSessionId && list.some((s) => s.id === routeSessionId)) {
        if (activeSessionId !== routeSessionId) {
          await selectSession(routeSessionId);
        }
      } else if (list.length > 0) {
        const first = list[0]!;
        if (!activeSessionId || !list.some((s) => s.id === activeSessionId)) {
          await selectSession(first.id);
          navigate(`/workbench/${activeProjectId}/${first.id}`, { replace: true });
        }
      } else {
        const created = await createSession({
          project_id: activeProjectId,
          title: 'New Session',
          mode: 'standard',
        });
        navigate(`/workbench/${activeProjectId}/${created.id}`, { replace: true });
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeProjectId]);

  // Keep URL aligned if activeSessionId changes via Fork/Delete/Subagent jump
  useEffect(() => {
    if (activeProjectId && activeSessionId && routeSessionId !== activeSessionId) {
      navigate(`/workbench/${activeProjectId}/${activeSessionId}`, { replace: true });
    }
  }, [activeProjectId, activeSessionId, routeSessionId, navigate]);

  const handleSelectProject = (nextProjectId: string) => {
    selectProject(nextProjectId);
    void selectSession(null);
    navigate(`/workbench/${nextProjectId}`);
  };

  const handleSelectSession = (nextSessionId: string) => {
    void selectSession(nextSessionId);
    if (activeProjectId) {
      navigate(`/workbench/${activeProjectId}/${nextSessionId}`);
    }
  };

  const handleCreateSession = async () => {
    if (!activeProjectId) return;
    const created = await createSession({
      project_id: activeProjectId,
      title: 'New Session',
      mode,
    });
    navigate(`/workbench/${activeProjectId}/${created.id}`);
  };

  const handleSearchChange = (q: string) => {
    setSearchQuery(q);
    if (searchTimerRef.current !== null) clearTimeout(searchTimerRef.current);
    if (!activeProjectId) return;
    searchTimerRef.current = setTimeout(() => {
      void fetchSessions(activeProjectId, q);
    }, 220);
  };

  const handleLogout = async () => {
    resetSessions();
    resetProjects();
    await logout();
    navigate('/login', { replace: true });
  };

  const handleCreateSessionWithPreset = async (presetId: string, presetName: string) => {
    if (!activeProjectId) return;
    const created = await createSession({
      project_id: activeProjectId,
      title: `${presetName} Session`,
      mode,
      preset_id: presetId,
    });
    navigate(`/workbench/${activeProjectId}/${created.id}`);
  };

  const handlePlanRequestModify = (callId: string, feedback: string) => {
    void submitApproval(callId, false, feedback);
    requestComposerFocus();
  };

  const activeProject = projects.find((p) => p.id === activeProjectId) ?? null;
  const projectFiles = activeProjectId ? (filesByProject[activeProjectId] ?? []) : [];
  const parentSessionTitle = activeSessionDetail?.parent_id
    ? (sessions.find((s) => s.id === activeSessionDetail.parent_id)?.title ?? null)
    : null;

  const mergedCitations = useMemo(
    () => ({ ...kbCitationsCache, ...projected.citationsByChunkId }),
    [kbCitationsCache, projected.citationsByChunkId],
  );

  const effectiveGoalProgress =
    projected.goalProgress ??
    (mode === 'goal' && projected.turns.length > 0
      ? {
          steps_used: projected.stepCount,
          max_steps: goalContract.max_steps,
          cost_usd: projected.waterline.cumulativeCostUsd,
          max_cost_usd: goalContract.max_cost_usd,
          consecutive_errors: 0,
          max_consecutive_errors: goalContract.max_consecutive_errors,
          completed: projected.goalCompleted,
          tripped_breaker: null,
        }
      : null);

  return (
    <>
      <ThreePaneShell
        leftPane={
          <>
            <ProjectSwitcher onSelectProject={handleSelectProject} />
            <SessionLineageTree
              sessions={sessions}
              activeSessionId={activeSessionId}
              searchQuery={searchQuery}
              loading={loadingSessions}
              onSearchChange={handleSearchChange}
              onCreateSession={() => void handleCreateSession()}
              onSelectSession={handleSelectSession}
              onDeleteSession={(sid) => void deleteSession(sid)}
            />
            <QuotaFooter onLogout={() => void handleLogout()} />
          </>
        }
        centerPane={
          <div
            className="relative flex h-full flex-col overflow-hidden"
            onMouseDown={handleCenterInteract}
            onKeyDown={handleCenterInteract}
          >
            <EdgeAuraOverlay state={edgeAuraState} />

            <SlimHeader
              session={activeSessionDetail}
              activeModel={projected.activeModel}
              waterlinePct={Math.round(projected.waterline.usageRatio * 100)}
              parentSessionTitle={parentSessionTitle}
              onSelectParentSession={handleSelectSession}
            />

            <MessageStream
              project={activeProject}
              projectFiles={projectFiles}
              streamItems={projected.streamItems}
              citationsByChunkId={mergedCitations}
              goalProgress={effectiveGoalProgress}
              showGoalBanner={mode === 'goal' || Boolean(projected.goalProgress)}
              primaryPendingApprovalId={projected.pendingApprovalCallId}
              isStreaming={isStreaming}
              reconnectingAttempt={reconnectingAttempt}
              loadingSession={loadingSession}
              eventsHasMore={eventsHasMore}
              loadingOlderEvents={loadingOlderEvents}
              streamError={streamError}
              onLoadOlderEvents={() => void loadOlderEvents()}
              onQuickPrompt={(prompt) => void sendMessage(prompt)}
              onForkAtSeq={(seq) => void forkAtSeq(seq)}
              onSubmitApproval={(callId, approved, reason) =>
                void submitApproval(callId, approved, reason)
              }
              onPlanRequestModify={handlePlanRequestModify}
              onOpenSubagentSession={handleSelectSession}
              onOpenFilePreview={openFilePreview}
            />

            <Composer
              projectId={activeProjectId}
              waterline={projected.waterline}
              canRollback={projected.canRollback}
              activeModel={projected.activeModel}
              fallbackEstimatedTokens={promptView?.total_estimated_tokens ?? 0}
              fallbackCachedPrefixTokens={promptView?.cached_prefix_tokens ?? 0}
              fallbackContextWindow={promptView?.context_window ?? 128_000}
            />
          </div>
        }
        rightPane={
          <InspectorPanel
            projectId={activeProjectId}
            promptView={promptView}
            loadingPromptView={loadingPromptView}
            cumulativeCostUsd={projected.waterline.cumulativeCostUsd}
            annotatedEvents={projected.annotatedEvents}
            eventsHasMore={eventsHasMore}
            eventsTotalCount={eventsTotalCount}
            loadingOlderEvents={loadingOlderEvents}
            projectFiles={projectFiles}
            previewAnchor={previewAnchor}
            onRefreshPromptView={() => void refreshPromptView()}
            onRefreshFiles={() => {
              if (activeProjectId) void fetchFiles(activeProjectId);
            }}
            onLoadOlderEvents={() => void loadOlderEvents()}
            onForkAtSeq={(seq) => void forkAtSeq(seq)}
            onCreateSessionWithPreset={(pid, pname) =>
              void handleCreateSessionWithPreset(pid, pname)
            }
          />
        }
      />
      <ApiKeysByokModal />
      <NewProjectModal />
      <KbModal />
    </>
  );
}
