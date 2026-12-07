import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { subscribeUserEvents } from '@/api/userEvents';
import { Composer } from '@/components/chat/Composer';
import { MessageStream } from '@/components/chat/MessageStream';
import { SlimHeader } from '@/components/chat/SlimHeader';
import { WorkspaceInstructionCapsule } from '@/components/chat/WorkspaceInstructionCapsule';
import { EdgeAuraOverlay } from '@/components/layout/EdgeAuraOverlay';
import { ThreePaneShell } from '@/components/layout/ThreePaneShell';
import { RightSidebar } from '@/components/right/RightSidebar';
import { FilePreviewRequest } from '@/components/right/filePreviewRequest';
import { NewProjectModal } from '@/components/settings/NewProjectModal';
import { SystemSettingsModal } from '@/components/settings/SystemSettingsModal';
import { MemoryProposalCard, useMemory } from '@/components/settings/MemoryPanel';
import { GlobalSearchModal } from '@/components/sidebar/GlobalSearchModal';
import { LeftSidebar } from '@/components/sidebar/LeftSidebar';
import { projectSessionUiState } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { SessionOut } from '@/types/api';
import type { EdgeAuraState } from '@/types/ui';

export function WorkbenchPage() {
  const navigate = useNavigate();
  const [previewRequest] = useState(() => new FilePreviewRequest());
  const requestedSession = useRef<{ id: string } | null>(null);
  const { projectId: routeProjectId, sessionId: routeSessionId } = useParams<{
    projectId?: string;
    sessionId?: string;
  }>();
  const authUserId = useAuthStore((s) => s.user?.id ?? null);

  const {
    mode,
    dismissedErrorAuraSeq,
    goalCompletedAuraActive,
    dismissErrorAura,
    requestComposerFocus,
    openFileTab,
    openExtensionsTab,
  } = useUiStore();

  const {
    projectTree,
    activeProjectId,
    kbCitationsCache,
    fetchProjectTree,
    selectProject,
  } = useProjectStore();

  const {
    activeSessionId,
    activeSessionDetail,
    sessionStatus,
    events,
    eventsHasMore,
    loadingSession,
    loadingOlderEvents,
    isStreaming,
    reconnectingAttempt,
    streamError,
    goalContract,
    enterWelcomeMode,
    selectSession,
    cancelSessionSelection,
    createSession,
    sendMessage,
    resolveInteraction,
    submitApproval,
    forkAtSeq,
    loadOlderEvents,
  } = useSessionStore();

  const projected = useMemo(
    () =>
      projectSessionUiState(events, {
        contextWindow: sessionStatus?.context_window ?? sessionStatus?.context.limit_tokens,
        defaultModel:
          activeSessionDetail?.model_id ||
          (typeof activeSessionDetail?.model_overrides_json?.model === 'string'
            ? activeSessionDetail.model_overrides_json.model
            : undefined),
        initialGoalProgress: activeSessionDetail?.goal_progress ?? null,
        sessionStatus: isStreaming ? 'running' : sessionStatus?.status ?? activeSessionDetail?.status,
        pendingInteraction: sessionStatus?.pending_interaction ?? null,
      }),
    [
      events,
      sessionStatus?.context_window,
      sessionStatus?.context.limit_tokens,
      sessionStatus?.pending_interaction,
      sessionStatus?.status,
      activeSessionDetail?.model_id,
      activeSessionDetail?.model_overrides_json,
      activeSessionDetail?.goal_progress,
      activeSessionDetail?.status,
      isStreaming,
    ],
  );

  const edgeAuraState: EdgeAuraState = useMemo(() => {
    if (
      projected.derivedStatus === 'awaiting_approval' ||
      projected.derivedStatus === 'awaiting_input'
    ) {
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

  // Channel 2: global user notification SSE (/api/events) for cross-session task_state & workspace files sync
  const [memoryRevision, setMemoryRevision] = useState(0);
  useEffect(() => {
    if (!authUserId) return;
    const resyncAll = () => {
      setMemoryRevision((value) => value + 1);
      void useProjectStore.getState().fetchProjectTree();
      const pid = useProjectStore.getState().activeProjectId;
      if (pid) {
        void useProjectStore.getState().fetchFiles(pid);
      }
      const sid = useSessionStore.getState().activeSessionId;
      if (sid) {
        void useSessionStore.getState().refreshSessionStatus(sid);
      }
    };

    return subscribeUserEvents({
      onReady: (isReconnect) => {
        if (isReconnect) {
          resyncAll();
        }
      },
      onSessionStatusChanged: (payload) => {
        useProjectStore.getState().applySessionStatusEvent(payload);
        useSessionStore.getState().syncActiveSessionFromUserEvent(payload);
      },
      onProjectFilesChanged: (payload) => {
        useProjectStore.getState().handleProjectFilesChanged(payload);
      },
      onMemoryChanged: () => setMemoryRevision((value) => value + 1),
      onResyncRequired: () => {
        resyncAll();
      },
    });
  }, [authUserId]);

  useEffect(() => {
    const restore = (event: PageTransitionEvent) => {
      const sessionId = useSessionStore.getState().activeSessionId;
      if (event.persisted && sessionId) void selectSession(sessionId);
    };
    window.addEventListener('pagehide', cancelSessionSelection);
    window.addEventListener('pageshow', restore);
    return () => {
      window.removeEventListener('pagehide', cancelSessionSelection);
      window.removeEventListener('pageshow', restore);
      cancelSessionSelection();
    };
  }, [cancelSessionSelection, selectSession]);

  useEffect(() => {
    if (routeSessionId) {
      if (requestedSession.current && requestedSession.current.id !== routeSessionId) {
        return;
      }
      if (requestedSession.current?.id === routeSessionId) {
        requestedSession.current = null;
      }
      const current = useSessionStore.getState();
      if (current.activeSessionId !== routeSessionId || (!current.activeSessionDetail && !current.loadingSession)) {
        void selectSession(routeSessionId);
      }
    } else if (useSessionStore.getState().activeSessionId !== null && !requestedSession.current) {
      enterWelcomeMode();
    }
  }, [routeSessionId, enterWelcomeMode, selectSession]);

  useEffect(() => {
    const { projectTree: knownProjects } = useProjectStore.getState();
    if (!knownProjects.length || (routeProjectId && !knownProjects.some((p) => p.id === routeProjectId))) {
      void fetchProjectTree(routeProjectId ?? null);
    }
  }, [authUserId, routeProjectId, fetchProjectTree]);

  useEffect(() => {
    if (!requestedSession.current && !loadingSession && activeSessionId && routeSessionId !== activeSessionId &&
        useSessionStore.getState().activeSessionId === activeSessionId) {
      const targetProj =
        projectTree.find((p) => p.sessions.some((s) => s.id === activeSessionId))?.id ??
        (activeSessionDetail?.id === activeSessionId ? activeSessionDetail.project_id : activeProjectId);
      if (targetProj) {
        navigate(`/workbench/${targetProj}/${activeSessionId}`, { replace: true });
      }
    }
  }, [
    activeSessionId,
    loadingSession,
    activeSessionDetail?.id,
    activeSessionDetail?.project_id,
    activeProjectId,
    projectTree,
    routeSessionId,
    navigate,
  ]);

  const handleNewSessionWelcome = () => {
    requestedSession.current = null;
    enterWelcomeMode();
    navigate('/workbench');
  };

  const selectAndNavigate = async (sessionId: string, projectId?: string) => {
    const request = { id: sessionId };
    requestedSession.current = request;
    try {
      await selectSession(sessionId);
      if (requestedSession.current !== request) return;
      const current = useSessionStore.getState();
      if (current.activeSessionId !== sessionId) return;
      const targetProjectId = projectId ?? current.activeSessionDetail?.project_id;
      if (targetProjectId) {
        const destination = `/workbench/${targetProjectId}/${sessionId}`;
        if (window.location.pathname !== destination) await navigate(destination);
      }
    } catch (err) {
      if (requestedSession.current === request) {
        useUiStore.getState().showToast(err instanceof Error ? err.message : '加载会话失败', 'error');
      }
    } finally {
      if (requestedSession.current === request) requestedSession.current = null;
    }
  };

  const handleSelectSessionObj = (session: SessionOut) => {
    void selectAndNavigate(session.id, session.project_id);
  };

  const handleSelectSessionById = (sessionId: string) => {
    const found = projectTree.flatMap((p) => p.sessions).find((s) => s.id === sessionId);
    if (found) {
      handleSelectSessionObj(found);
      return;
    }
    void selectAndNavigate(sessionId);
  };

  const handleCreateSessionInProject = async (projectId: string) => {
    try {
      const created = await createSession({ project_id: projectId, mode: 'standard' });
      useUiStore.getState().setMode('standard');
      navigate(`/workbench/${created.project_id}/${created.id}`);
    } catch (err) {
      useUiStore.getState().showToast(err instanceof Error ? err.message : '创建会话失败', 'error');
    }
  };

  const handlePlanRequestModify = (
    callId: string,
    feedback: string,
    suspensionId?: string | null,
  ) => {
    void submitApproval(
      callId,
      false,
      feedback,
      suspensionId ?? projected.pendingApprovalSuspensionId,
    );
    requestComposerFocus();
  };

  const activeProject =
    projectTree.find((p) => p.id === (routeProjectId ?? activeSessionDetail?.project_id ?? activeProjectId)) ??
    projectTree.find((p) => p.is_default) ??
    projectTree[0] ??
    null;
  const workspaceProjectId = routeProjectId ?? activeProject?.id ?? null;
  const handleOpenFilePreview = useCallback(
    (path: string, start?: number, end?: number) => {
      previewRequest.cancelTransferUnless(`${workspaceProjectId ?? ''}\0${path}`);
      openFileTab(path, start, end, workspaceProjectId);
    },
    [openFileTab, previewRequest, workspaceProjectId],
  );
  const memory = useMemory(workspaceProjectId, memoryRevision);
  const memoryEnabled = useAuthStore((s) => s.user?.preferences?.memory_enabled ?? true);
  const latestTurnId = projected.turns.at(-1)?.turnId;
  const passiveMemory = memoryEnabled && !isStreaming && activeSessionId && latestTurnId
    ? memory.data?.pending.find((proposal) => proposal.session_id === activeSessionId
      && proposal.turn_id === latestTurnId && proposal.origin === 'tool')
    : undefined;

  useEffect(() => {
    useUiStore.getState().setActiveTabProject(workspaceProjectId);
  }, [workspaceProjectId]);

  const allSessions = useMemo(() => projectTree.flatMap((p) => p.sessions), [projectTree]);
  const parentSessionTitle = activeSessionDetail?.parent_id
    ? (allSessions.find((s) => s.id === activeSessionDetail.parent_id)?.title ?? activeSessionDetail.parent_title ?? null)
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
            onOpenExtensions={() => openExtensionsTab(workspaceProjectId)}
            onNewSessionWelcome={handleNewSessionWelcome}
            onSelectSession={handleSelectSessionObj}
            onCreateSessionInProject={(pid) => void handleCreateSessionInProject(pid)}
          />
        }
        centerPane={
          <div
            className="relative flex h-full flex-col overflow-clip"
            onMouseDown={handleCenterInteract}
            onKeyDown={handleCenterInteract}
          >
            <EdgeAuraOverlay state={edgeAuraState} />

            <SlimHeader
              project={activeProject}
              session={activeSessionDetail}
              waterlinePct={Math.round(
                (sessionStatus?.context.usage_ratio ?? projected.waterline.usageRatio) * 100,
              )}
              parentSessionTitle={parentSessionTitle}
              onSelectParentSession={handleSelectSessionById}
            />
            {workspaceProjectId && <WorkspaceInstructionCapsule key={workspaceProjectId} projectId={workspaceProjectId}
              onChanged={() => setMemoryRevision((value) => value + 1)} />}

            <MessageStream
              key={activeSessionId ?? activeProject?.id ?? 'welcome'}
              project={activeProject}
              passiveMemoryCard={passiveMemory && <MemoryProposalCard key={passiveMemory.id}
                proposal={passiveMemory} review={memory.review} passive onResolved={requestComposerFocus} />}
              hasActiveSession={Boolean(activeSessionId)}
              sessionId={activeSessionId}
              streamItems={projected.streamItems}
              todos={projected.todos}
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
              onQuickPrompt={(prompt) => void sendMessage(prompt, { projectId: activeProject?.id })}
              onForkAtSeq={(seq) => void forkAtSeq(seq)}
              onSubmitApproval={(callId, approved, reason, suspensionId) =>
                void submitApproval(
                  callId,
                  approved,
                  reason,
                  suspensionId ?? projected.pendingApprovalSuspensionId,
                )
              }
              onResolveInteraction={(suspensionId, payload) =>
                void resolveInteraction(suspensionId, payload)
              }
              onPlanRequestModify={handlePlanRequestModify}
              onOpenSubagentSession={handleSelectSessionById}
              onOpenFilePreview={handleOpenFilePreview}
            />

            <Composer
              projectId={activeProject?.id ?? null}
              waterline={projected.waterline}
              collaborationStatus={projected.collaborationStatus}
            />
          </div>
        }
        rightPane={
          <RightSidebar
            projectId={workspaceProjectId}
            projectName={activeProject?.name ?? 'Reverie'}
            sessionId={activeSessionId}
            contextRevision={memoryRevision}
            previewRequest={previewRequest}
          />
        }
      />
      <GlobalSearchModal
        onSelectSession={(sessionId, projectId) => void selectAndNavigate(sessionId, projectId)}
        onSelectProject={selectProject}
      />
      <SystemSettingsModal memory={memory} />
      <NewProjectModal />
    </>
  );
}
