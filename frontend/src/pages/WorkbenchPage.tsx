import { useEffect, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ThreePaneShell } from '@/components/layout/ThreePaneShell';
import { ApiKeysByokModal } from '@/components/settings/ApiKeysByokModal';
import { NewProjectModal } from '@/components/settings/NewProjectModal';
import { ProjectSwitcher } from '@/components/sidebar/ProjectSwitcher';
import { QuotaFooter } from '@/components/sidebar/QuotaFooter';
import { SessionLineageTree } from '@/components/sidebar/SessionLineageTree';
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
  const { projects, activeProjectId, fetchProjects, selectProject, reset: resetProjects } =
    useProjectStore();
  const {
    sessions,
    activeSessionId,
    searchQuery,
    loadingSessions,
    setSearchQuery,
    fetchSessions,
    selectSession,
    createSession,
    deleteSession,
    reset: resetSessions,
  } = useSessionStore();

  const searchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Initial load of projects
  useEffect(() => {
    void fetchProjects(routeProjectId ?? null);
  }, [fetchProjects, routeProjectId]);

  // Load sessions when activeProjectId changes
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
          <div className="flex h-full items-center justify-center p-6">
            <div className="optical-card rounded-[14px] px-6 py-5 text-center">
              <div className="text-[14px] font-semibold">
                {activeProject ? activeProject.name : 'Reverie Workbench'}
              </div>
              <div className="mt-1 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                Session: {activeSessionId ?? 'Initializing…'}
              </div>
            </div>
          </div>
        }
        rightPane={
          <div className="flex h-full items-center justify-center p-4 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
            Inspector Ready
          </div>
        }
      />
      <ApiKeysByokModal />
      <NewProjectModal />
    </>
  );
}
