import { useEffect, useMemo } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Composer } from '@/components/chat/Composer';
import { MessageStream } from '@/components/chat/MessageStream';
import { SlimHeader } from '@/components/chat/SlimHeader';
import { InspectorPanel } from '@/components/inspector/InspectorPanel';
import { EdgeAuraOverlay } from '@/components/layout/EdgeAuraOverlay';
import { ThreePaneShell } from '@/components/layout/ThreePaneShell';
import { ApiKeysByokModal } from '@/components/settings/ApiKeysByokModal';
import { NewProjectModal } from '@/components/settings/NewProjectModal';
import { GlobalSearchModal } from '@/components/sidebar/GlobalSearchModal';
import { LeftSidebar } from '@/components/sidebar/LeftSidebar';
import { projectSessionUiState } from '@/core/eventProjector';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { SessionOut } from '@/types/api';
import type { EdgeAuraState } from '@/types/ui';

export function WorkbenchPage() {
  const navigate = useNavigate();
  const { projectId: routeProjectId, sessionId: routeSessionId } = useParams<{
    projectId?: string;
    sessionId?: string;
  }>();

  const {
    mode,
    previewAnchor,
    dismissedErrorAuraSeq,
    goalCompletedAuraActive,
    dismissErrorAura,
    requestComposerFocus,
    openFileTab,
  } = useUiStore();

  const {
    projectTree,
    activeProjectId,
    filesByProject,
    kbCitationsCache,
    fetchProjectTree,
    fetchFiles,
    selectProject,
  } = useProjectStore();

  const {
    activeSessionId,
    activeSessionDetail,
    events,
    eventsHasMore,
    eventsTotalCount,
    loadingSession,
    loadingOlderEvents,
    promptView,
    loadingPromptView,
    isStreaming,
    reconnectingAttempt,
    streamError,
    goalContract,
    enterWelcomeMode,
    selectSession,
    createSession,
    sendMessage,
    submitApproval,
    forkAtSeq,
    loadOlderEvents,
    refreshPromptView,
  } = useSessionStore();

  // Single-source-of-truth deterministic projection from SessionEvent[]
  const projected = useMemo(
    () =>
      projectSessionUiState(events, {
        contextWindow: promptView?.context_window,
        defaultModel:
          activeSessionDetail?.model_id ||
          (typeof activeSessionDetail?.model_overrides_json?.model === 'string'
            ? activeSessionDetail.model_overrides_json.model
            : undefined),
        initialGoalProgress: activeSessionDetail?.goal_progress ?? null,
      }),
    [
      events,
      promptView?.context_window,
      activeSessionDetail?.model_id,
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

  const handleCenterInteract = () => {
    if (edgeAuraState === 'error') {
      dismissErrorAura(projected.latestSeq);
    }
  };

  // Load multi-project tree on mount
  useEffect(() => {
    void (async () => {
      const tree = await fetchProjectTree(routeProjectId ?? null);
      if (routeSessionId) {
        if (useSessionStore.getState().activeSessionId !== routeSessionId) {
          await selectSession(routeSessionId);
        }
      } else if (!routeSessionId && tree.length > 0) {
        // Stay on Welcome View cleanly unless a session route is explicitly open
        if (useSessionStore.getState().activeSessionId !== null) {
          enterWelcomeMode();
        }
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeProjectId, routeSessionId]);

  // Keep URL synced when quick-start / fork / duplicate resolves a sessionId
  useEffect(() => {
    if (activeSessionId && routeSessionId !== activeSessionId) {
      const targetProj =
        activeSessionDetail?.project_id ?? activeProjectId ?? projectTree[0]?.id;
      if (targetProj) {
        navigate(`/workbench/${targetProj}/${activeSessionId}`, { replace: true });
      }
    }
  }, [activeSessionId, activeSessionDetail?.project_id, activeProjectId, projectTree, routeSessionId, navigate]);

  const handleNewSessionWelcome = () => {
    enterWelcomeMode();
    navigate('/workbench');
  };

  const handleSelectSessionObj = (session: SessionOut) => {
    selectProject(session.project_id);
    void selectSession(session.id);
    navigate(`/workbench/${session.project_id}/${session.id}`);
  };

  const handleSelectSessionById = (sessionId: string) => {
    const found = projectTree
      .flatMap((p) => p.sessions)
      .find((s) => s.id === sessionId);
    if (found) {
      handleSelectSessionObj(found);
      return;
    }
    void selectSession(sessionId);
    if (activeProjectId) {
      navigate(`/workbench/${activeProjectId}/${sessionId}`);
    }
  };

  const handleCreateSessionInProject = async (projectId: string) => {
    selectProject(projectId);
    const created = await createSession({
      project_id: projectId,
      title: '新会话',
      mode: 'standard',
    });
    navigate(`/workbench/${projectId}/${created.id}`);
  };

  const handleSelectProject = (projectId: string) => {
    selectProject(projectId);
  };

  const handleCreateSessionWithPreset = async (presetId: string, presetName: string) => {
    const targetProjectId = activeProjectId ?? projectTree[0]?.id;
    if (!targetProjectId) return;
    const created = await createSession({
      project_id: targetProjectId,
      title: `${presetName}`,
      mode,
      preset_id: presetId,
    });
    navigate(`/workbench/${targetProjectId}/${created.id}`);
  };

  const handlePlanRequestModify = (callId: string, feedback: string) => {
    void submitApproval(callId, false, feedback);
    requestComposerFocus();
  };

  const activeProject =
    projectTree.find((p) => p.id === (activeSessionDetail?.project_id ?? activeProjectId)) ??
    projectTree.find((p) => p.is_default) ??
    projectTree[0] ??
    null;

  const projectFiles = activeProject ? (filesByProject[activeProject.id] ?? []) : [];
  const allSessions = useMemo(
    () => projectTree.flatMap((p) => p.sessions),
    [projectTree],
  );
  const parentSessionTitle = activeSessionDetail?.parent_id
    ? (allSessions.find((s) => s.id === activeSessionDetail.parent_id)?.title ?? null)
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
          <LeftSidebar
            onNewSessionWelcome={handleNewSessionWelcome}
            onSelectSession={handleSelectSessionObj}
            onCreateSessionInProject={(pid) => void handleCreateSessionInProject(pid)}
          />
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
              onSelectParentSession={handleSelectSessionById}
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
              onOpenSubagentSession={handleSelectSessionById}
              onOpenFilePreview={openFileTab}
            />

            <Composer
              projectId={activeProject?.id ?? null}
              waterline={projected.waterline}
              canRollback={false}
              activeModel={projected.activeModel}
              fallbackEstimatedTokens={promptView?.total_estimated_tokens ?? 0}
              fallbackCachedPrefixTokens={promptView?.cached_prefix_tokens ?? 0}
              fallbackContextWindow={promptView?.context_window ?? 128_000}
            />
          </div>
        }
        rightPane={
          <InspectorPanel
            projectId={activeProject?.id ?? null}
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
              if (activeProject) void fetchFiles(activeProject.id);
            }}
            onLoadOlderEvents={() => void loadOlderEvents()}
            onForkAtSeq={(seq) => void forkAtSeq(seq)}
            onCreateSessionWithPreset={(pid, pname) =>
              void handleCreateSessionWithPreset(pid, pname)
            }
          />
        }
      />
      <GlobalSearchModal
        onSelectSession={handleSelectSessionObj}
        onSelectProject={handleSelectProject}
      />
      <ApiKeysByokModal />
      <NewProjectModal />
    </>
  );
}
