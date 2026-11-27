import { useEffect, useMemo, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Composer } from '@/components/chat/Composer';
import { MessageStream } from '@/components/chat/MessageStream';
import { SlimHeader } from '@/components/chat/SlimHeader';
import { InspectorPanel } from '@/components/inspector/InspectorPanel';
import { ThreePaneShell } from '@/components/layout/ThreePaneShell';
import { ApiKeysByokModal } from '@/components/settings/ApiKeysByokModal';
import { NewProjectModal } from '@/components/settings/NewProjectModal';
import { ProjectSwitcher } from '@/components/sidebar/ProjectSwitcher';
import { QuotaFooter } from '@/components/sidebar/QuotaFooter';
import { SessionLineageTree } from '@/components/sidebar/SessionLineageTree';
import { projectSessionUiState } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';

export function WorkbenchPage() {
  const navigate = useNavigate();
  const { projectId: routeProjectId, sessionId: routeSessionId } = useParams<{
    projectId?: string;
    sessionId?: string;
  }>();

  const { logout } = useAuthStore();
  const {
    projects,
    activeProjectId,
    filesByProject,
    fetchProjects,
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
      }),
    [events, promptView?.context_window, activeSessionDetail?.model_overrides_json],
  );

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

  // Keep URL aligned if activeSessionId changes via Fork/Delete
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
      mode: 'standard',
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

  const activeProject = projects.find((p) => p.id === activeProjectId) ?? null;
  const projectFiles = activeProjectId ? (filesByProject[activeProjectId] ?? []) : [];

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
          <div className="flex h-full flex-col overflow-hidden">
            <SlimHeader
              session={activeSessionDetail}
              activeModel={projected.activeModel}
              onSelectParentSession={handleSelectSession}
            />

            <MessageStream
              project={activeProject}
              projectFiles={projectFiles}
              streamItems={projected.streamItems}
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
            promptView={promptView}
            loadingPromptView={loadingPromptView}
            cumulativeCostUsd={projected.waterline.cumulativeCostUsd}
            annotatedEvents={projected.annotatedEvents}
            eventsHasMore={eventsHasMore}
            eventsTotalCount={eventsTotalCount}
            loadingOlderEvents={loadingOlderEvents}
            projectFiles={projectFiles}
            onRefreshPromptView={() => void refreshPromptView()}
            onLoadOlderEvents={() => void loadOlderEvents()}
            onForkAtSeq={(seq) => void forkAtSeq(seq)}
          />
        }
      />
      <ApiKeysByokModal />
      <NewProjectModal />
    </>
  );
}
