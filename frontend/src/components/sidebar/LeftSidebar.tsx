import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  Copy,
  Folder,
  FolderOpen,
  FolderPlus,
  ListFilter,
  MoreVertical,
  PanelLeftClose,
  Pencil,
  Pin,
  PinOff,
  Plus,
  Puzzle,
  Search,
  Settings,
  Trash2,
} from 'lucide-react';
import { ReverieLogo } from '@/components/common/ReverieLogo';
import { UserAvatar } from '@/components/common/UserAvatar';
import { formatRelativeTime } from '@/core/formatTime';
import { useAuthStore } from '@/stores/authStore';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ProjectWithSessionsOut, SessionOut } from '@/types/api';

type ProjectSortMode = 'recent' | 'name';
type SessionFilterMode = 'all' | 'active';

interface LeftSidebarProps {
  onOpenExtensions: () => void;
  onNewSessionWelcome: () => void;
  onSelectSession: (session: SessionOut) => void;
  onCreateSessionInProject: (projectId: string) => void;
}

/**
 * Minimalist Airy Left Sidebar strictly aligned with Reference Image 1:
 * - Top: Reverie gradient SVG logo + Search & Collapse Left icons
 * - Borderless quick entries: "+ 新建会话" & "[Puzzle] 自定义扩展"
 * - Multi-project collapsible tree ("项目列表") with hover ⋮ / + actions & 3-state session indicators
 * - Bottom account bar: circular avatar + display name + Settings gear
 */
export function LeftSidebar({
  onOpenExtensions,
  onNewSessionWelcome,
  onSelectSession,
  onCreateSessionInProject,
}: LeftSidebarProps) {
  const { user } = useAuthStore();
  const {
    projectTree,
    expandedProjectIds,
    toggleProjectExpanded,
    updateProject,
    deleteProject,
  } = useProjectStore();
  const {
    activeSessionId,
    updateSessionMeta,
    duplicateSession,
    deleteSession,
  } = useSessionStore();
  const {
    toggleLeft,
    setGlobalSearchOpen,
    setNewProjectModalOpen,
    openSettings,
    showToast,
  } = useUiStore();

  const [sortMode, setSortMode] = useState<ProjectSortMode>('recent');
  const [filterMode, setFilterMode] = useState<SessionFilterMode>('all');
  const [filterMenuOpen, setFilterMenuOpen] = useState(false);

  const [openProjectMenuId, setOpenProjectMenuId] = useState<string | null>(null);
  const [openSessionMenuId, setOpenSessionMenuId] = useState<string | null>(null);

  const [renamingProjectId, setRenamingProjectId] = useState<string | null>(null);
  const [renameProjectDraft, setRenameProjectDraft] = useState('');

  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null);
  const [renameSessionDraft, setRenameSessionDraft] = useState('');

  const filterRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (filterRef.current && !filterRef.current.contains(target)) {
        setFilterMenuOpen(false);
      }
      if (!target?.closest('[data-sidebar-menu="true"]')) {
        setOpenProjectMenuId(null);
        setOpenSessionMenuId(null);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  const visibleProjects = useMemo<ProjectWithSessionsOut[]>(() => {
    const sorted = [...projectTree].sort((a, b) => {
      if (a.is_default !== b.is_default) return a.is_default ? -1 : 1;
      if (sortMode === 'name') return a.name.localeCompare(b.name, 'zh-CN');
      return new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime();
    });

    if (filterMode === 'all') return sorted;

    return sorted
      .map((p) => ({
        ...p,
        sessions: p.sessions.filter(
          (s) => s.task_state === 'running' || s.task_state === 'unread',
        ),
      }))
      .filter((p) => p.sessions.length > 0 || p.is_default);
  }, [projectTree, sortMode, filterMode]);

  const commitProjectRename = async (projectId: string) => {
    const trimmed = renameProjectDraft.trim();
    setRenamingProjectId(null);
    if (!trimmed) return;
    try {
      await updateProject(projectId, { name: trimmed });
      showToast('项目名称已更新', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const handleDeleteProject = async (project: ProjectWithSessionsOut) => {
    setOpenProjectMenuId(null);
    if (project.is_default) {
      showToast('默认文件夹不可删除', 'info');
      return;
    }
    const ok = window.confirm(`确定删除项目「${project.name}」及其会话与文件吗？`);
    if (!ok) return;
    try {
      await deleteProject(project.id);
      showToast(`已删除项目「${project.name}」`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除项目失败', 'error');
    }
  };

  const commitSessionRename = async (sessionId: string) => {
    const trimmed = renameSessionDraft.trim();
    setRenamingSessionId(null);
    if (!trimmed) return;
    try {
      await updateSessionMeta(sessionId, { title: trimmed });
    } catch (err) {
      showToast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const displayName = user?.display_name || user?.username || 'User';

  return (
    <div
      data-testid="left-sidebar"
      className="flex h-full flex-col select-none"
      style={{ backgroundColor: 'var(--bg-rail)' }}
    >
      {/* Top Brand Wordmark & Dual Minimal Icons */}
      <div className="flex h-[56px] shrink-0 items-center justify-between px-4 pt-1">
        <button
          type="button"
          onClick={onNewSessionWelcome}
          className="flex items-center rounded-md py-1 focus:outline-none"
          title="返回欢迎页"
        >
          <ReverieLogo height={30} />
        </button>

        <div className="flex items-center gap-1">
          <button
            type="button"
            data-testid="sidebar-search-btn"
            onClick={(event) => { event.currentTarget.focus(); setGlobalSearchOpen(true); }}
            title="搜索项目与会话 (Ctrl+K)"
            className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="全局搜索"
          >
            <Search size={17} strokeWidth={1.7} />
          </button>

          <button
            type="button"
            data-testid="sidebar-collapse-btn"
            onClick={toggleLeft}
            title="收起左侧栏"
            className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="收起左侧栏"
          >
            <PanelLeftClose size={17} strokeWidth={1.7} />
          </button>
        </div>
      </div>

      {/* Borderless Quick Entries */}
      <div className="shrink-0 space-y-0.5 px-2.5 pb-4 pt-1">
        <button
          type="button"
          data-testid="sidebar-new-session-btn"
          onClick={onNewSessionWelcome}
          className="flex w-full items-center gap-2.5 rounded-[10px] px-2.5 py-2 text-[14px] font-normal transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-primary)' }}
        >
          <Plus size={17} strokeWidth={1.75} style={{ color: 'var(--fg-secondary)' }} />
          <span>新建会话</span>
        </button>

        <button
          type="button"
          data-testid="sidebar-extensions-btn"
          onClick={onOpenExtensions}
          className="flex w-full items-center gap-2.5 rounded-[10px] px-2.5 py-2 text-[14px] font-normal transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-primary)' }}
        >
          <Puzzle size={17} strokeWidth={1.7} style={{ color: 'var(--fg-secondary)' }} />
          <span>自定义扩展</span>
        </button>
      </div>

      {/* Multi-Project Tree Section Header */}
      <div className="flex shrink-0 items-center justify-between px-4 pb-1.5 pt-1">
        <span
          className="text-[12.5px] font-medium tracking-[0.01em]"
          style={{ color: 'var(--fg-secondary)' }}
        >
          项目列表
        </span>

        <div className="flex items-center gap-0.5">
          <div ref={filterRef} className="relative">
            <button
              type="button"
              data-testid="sidebar-filter-btn"
              onClick={() => setFilterMenuOpen((v) => !v)}
              title="筛选与排序"
              className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{
                color:
                  filterMode === 'active' || sortMode === 'name'
                    ? 'var(--accent-cobalt-solid)'
                    : 'var(--fg-muted)',
              }}
              aria-label="筛选与排序"
            >
              <ListFilter size={15} strokeWidth={1.75} />
            </button>

            {filterMenuOpen && (
              <div
                className="optical-popover absolute right-0 top-8 z-30 w-44 rounded-[12px] p-1.5 text-[12.5px]"
                style={{ color: 'var(--fg-primary)' }}
              >
                <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  排序方式
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setSortMode('recent');
                    setFilterMenuOpen(false);
                  }}
                  className="flex w-full items-center justify-between rounded-[8px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                >
                  <span>最近更新</span>
                  {sortMode === 'recent' && <Check size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSortMode('name');
                    setFilterMenuOpen(false);
                  }}
                  className="flex w-full items-center justify-between rounded-[8px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                >
                  <span>按名称排序</span>
                  {sortMode === 'name' && <Check size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />}
                </button>

                <div
                  className="my-1 border-t"
                  style={{ borderColor: 'var(--border-subtle)' }}
                />

                <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  任务筛选
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setFilterMode('all');
                    setFilterMenuOpen(false);
                  }}
                  className="flex w-full items-center justify-between rounded-[8px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                >
                  <span>全部会话</span>
                  {filterMode === 'all' && <Check size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setFilterMode('active');
                    setFilterMenuOpen(false);
                  }}
                  className="flex w-full items-center justify-between rounded-[8px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                >
                  <span>仅运行中与未读</span>
                  {filterMode === 'active' && <Check size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />}
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            data-testid="sidebar-new-project-btn"
            onClick={(event) => { event.currentTarget.focus(); setNewProjectModalOpen(true); }}
            title="新建项目文件夹"
            className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="新建项目文件夹"
          >
            <FolderPlus size={15} strokeWidth={1.75} />
          </button>
        </div>
      </div>

      {/* Collapsible Project -> Sessions Two-Level Tree */}
      <div className="rev-scroll min-h-0 flex-1 overflow-y-auto px-2.5 pb-4">
        {visibleProjects.length === 0 ? (
          <div className="px-3 py-8 text-center text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
            暂无项目文件夹
          </div>
        ) : (
          <div className="space-y-1">
            {visibleProjects.map((project) => {
              const expanded = Boolean(expandedProjectIds[project.id]);
              const isRenamingProj = renamingProjectId === project.id;

              return (
                <div key={project.id} data-testid={`project-group-${project.id}`}>
                  {/* Project Folder Row */}
                  <div className="group relative flex items-center gap-1 rounded-[9px] px-2 py-1.5 transition-colors hover:bg-[var(--hover-wash)]">
                    <button
                      type="button"
                      onClick={() => toggleProjectExpanded(project.id)}
                      className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    >
                      {expanded ? (
                        <FolderOpen
                          size={15}
                          strokeWidth={1.7}
                          className="shrink-0"
                          style={{ color: 'var(--fg-secondary)' }}
                        />
                      ) : (
                        <Folder
                          size={15}
                          strokeWidth={1.7}
                          className="shrink-0"
                          style={{ color: 'var(--fg-secondary)' }}
                        />
                      )}

                      {isRenamingProj ? (
                        <input
                          type="text"
                          autoFocus
                          value={renameProjectDraft}
                          onChange={(e) => setRenameProjectDraft(e.target.value)}
                          onClick={(e) => e.stopPropagation()}
                          onBlur={() => void commitProjectRename(project.id)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') void commitProjectRename(project.id);
                            if (e.key === 'Escape') setRenamingProjectId(null);
                          }}
                          className="min-w-0 flex-1 rounded px-1.5 py-0.5 text-[13.5px] font-medium outline-none"
                          style={{
                            backgroundColor: 'var(--bg-surface)',
                            boxShadow: '0 0 0 1.5px var(--accent-cobalt-solid)',
                          }}
                        />
                      ) : (
                        <span
                          className="truncate text-[13.5px] font-medium"
                          style={{ color: 'var(--fg-primary)' }}
                        >
                          {project.name}
                        </span>
                      )}
                    </button>

                    {/* Hover Actions: ⋮ menu & + quick create session */}
                    {!isRenamingProj && (
                      <div
                        data-sidebar-menu="true"
                        className={`flex shrink-0 items-center gap-0.5 transition-opacity ${
                          openProjectMenuId === project.id
                            ? 'opacity-100'
                            : 'opacity-0 group-hover:opacity-100 focus-within:opacity-100'
                        }`}
                      >
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setOpenSessionMenuId(null);
                            setOpenProjectMenuId((cur) =>
                              cur === project.id ? null : project.id,
                            );
                          }}
                          title="项目操作"
                          className="flex h-6 w-6 items-center justify-center rounded-[6px] hover:bg-[var(--hover-wash-strong)]"
                          style={{ color: 'var(--fg-muted)' }}
                          aria-label="项目更多操作"
                        >
                          <MoreVertical size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onCreateSessionInProject(project.id);
                          }}
                          title={`在「${project.name}」中新建会话`}
                          className="flex h-6 w-6 items-center justify-center rounded-[6px] hover:bg-[var(--hover-wash-strong)]"
                          style={{ color: 'var(--fg-muted)' }}
                          aria-label="在项目中新建会话"
                        >
                          <Plus size={14} />
                        </button>
                      </div>
                    )}

                    {/* Project Overflow Popover */}
                    {openProjectMenuId === project.id && (
                      <div
                        data-sidebar-menu="true"
                        className="optical-popover absolute right-2 top-8 z-30 w-40 rounded-[12px] p-1 text-[12.5px]"
                      >
                        <button
                          type="button"
                          onClick={() => {
                            setOpenProjectMenuId(null);
                            onCreateSessionInProject(project.id);
                          }}
                          className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                        >
                          <Plus size={13} />
                          <span>新建会话任务</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setOpenProjectMenuId(null);
                            setRenameProjectDraft(project.name);
                            setRenamingProjectId(project.id);
                          }}
                          className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                        >
                          <Pencil size={13} />
                          <span>更改项目名称</span>
                        </button>
                        {!project.is_default && (
                          <button
                            type="button"
                            onClick={() => void handleDeleteProject(project)}
                            className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                            style={{ color: 'var(--accent-coral-solid)' }}
                          >
                            <Trash2 size={13} />
                            <span>删除项目</span>
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Child Sessions under Project */}
                  {expanded && project.sessions.length > 0 && (
                    <div className="mt-0.5 space-y-0.5 pl-6">
                      {project.sessions.map((session) => {
                        const isActive = session.id === activeSessionId;
                        const isRenamingSess = renamingSessionId === session.id;

                        return (
                          <div
                            key={session.id}
                            data-testid={`session-item-${session.id}`}
                            data-task-state={session.task_state}
                            onClick={() => {
                              if (!isRenamingSess) onSelectSession(session);
                            }}
                            className="group/sess relative flex cursor-pointer items-center gap-2 rounded-[9px] px-2.5 py-1.5 transition-colors"
                            style={{
                              backgroundColor: isActive ? 'var(--bg-active)' : 'transparent',
                            }}
                            onMouseEnter={(e) => {
                              if (!isActive) {
                                e.currentTarget.style.backgroundColor = 'var(--hover-wash)';
                              }
                            }}
                            onMouseLeave={(e) => {
                              if (!isActive) {
                                e.currentTarget.style.backgroundColor = 'transparent';
                              }
                            }}
                          >
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                if (!isRenamingSess) onSelectSession(session);
                              }}
                              className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                            >
                              {session.is_pinned && (
                                <Pin
                                  size={11}
                                  className="shrink-0"
                                  style={{ color: 'var(--accent-cobalt-solid)' }}
                                />
                              )}
                              {isRenamingSess ? (
                                <input
                                  type="text"
                                  autoFocus
                                  value={renameSessionDraft}
                                  onChange={(e) => setRenameSessionDraft(e.target.value)}
                                  onClick={(e) => e.stopPropagation()}
                                  onBlur={() => void commitSessionRename(session.id)}
                                  onKeyDown={(e) => {
                                    if (e.key === 'Enter') void commitSessionRename(session.id);
                                    if (e.key === 'Escape') setRenamingSessionId(null);
                                  }}
                                  className="min-w-0 flex-1 rounded px-1.5 py-0.5 text-[13.5px] outline-none"
                                  style={{
                                    backgroundColor: 'var(--bg-surface)',
                                    boxShadow: '0 0 0 1.5px var(--accent-cobalt-solid)',
                                  }}
                                />
                              ) : (
                                <span
                                  className="truncate text-[13.5px]"
                                  style={{
                                    color: isActive ? 'var(--fg-primary)' : 'var(--fg-primary)',
                                    fontWeight: isActive ? 500 : 400,
                                  }}
                                >
                                  {session.title || '新会话'}
                                </span>
                              )}
                            </button>

                            {/* Right Side: Tri-state indicator (running pulse / unread blue dot / idle relative time) or hover menu */}
                            {!isRenamingSess && (
                              <div
                                data-sidebar-menu="true"
                                className="flex shrink-0 items-center gap-1"
                              >
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenProjectMenuId(null);
                                    setOpenSessionMenuId((cur) =>
                                      cur === session.id ? null : session.id,
                                    );
                                  }}
                                  className={`flex size-6 items-center justify-center rounded-[5px] transition-opacity hover:bg-[var(--hover-wash-strong)] focus-visible:opacity-100 ${
                                    openSessionMenuId === session.id
                                      ? 'opacity-100'
                                      : 'opacity-0 group-hover/sess:opacity-100'
                                  }`}
                                  style={{ color: 'var(--fg-muted)' }}
                                  aria-label="会话操作"
                                >
                                  <MoreVertical size={12} />
                                </button>

                                {session.task_state === 'running' ? (
                                  session.status === 'awaiting_approval' ||
                                  session.status === 'awaiting_input' ? (
                                    <span
                                      title={
                                        session.status === 'awaiting_input'
                                          ? '等待输入'
                                          : '等待确认'
                                      }
                                      data-testid={`session-dot-waiting-${session.id}`}
                                      className="mr-1 inline-block h-2 w-2 rounded-full"
                                      style={{
                                        backgroundColor: 'var(--accent-amber-solid)',
                                      }}
                                    />
                                  ) : (
                                    <span
                                      title="运行中"
                                      data-testid={`session-dot-running-${session.id}`}
                                      className="rev-task-dot-running mr-1"
                                    />
                                  )
                                ) : session.task_state === 'unread' ? (
                                  <span
                                    title="已完成（未读）"
                                    className="rev-task-dot-unread mr-1"
                                  />
                                ) : (
                                  <span
                                    className="tabular-nums text-[12px]"
                                    style={{ color: 'var(--fg-muted)' }}
                                  >
                                    {formatRelativeTime(session.updated_at)}
                                  </span>
                                )}
                              </div>
                            )}

                            {/* Session Context Popover */}
                            {openSessionMenuId === session.id && (
                              <div
                                data-sidebar-menu="true"
                                className="optical-popover absolute right-2 top-8 z-30 w-36 rounded-[12px] p-1 text-[12.5px]"
                              >
                                <button
                                  type="button"
                                  onClick={() => {
                                    setOpenSessionMenuId(null);
                                    setRenameSessionDraft(session.title);
                                    setRenamingSessionId(session.id);
                                  }}
                                  className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                                >
                                  <Pencil size={13} />
                                  <span>重命名</span>
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setOpenSessionMenuId(null);
                                    void updateSessionMeta(session.id, {
                                      is_pinned: !session.is_pinned,
                                    });
                                  }}
                                  className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                                >
                                  {session.is_pinned ? <PinOff size={13} /> : <Pin size={13} />}
                                  <span>{session.is_pinned ? '取消置顶' : '置顶会话'}</span>
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setOpenSessionMenuId(null);
                                    void duplicateSession(session.id);
                                  }}
                                  className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                                >
                                  <Copy size={13} />
                                  <span>复制会话</span>
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setOpenSessionMenuId(null);
                                    void deleteSession(session.id);
                                  }}
                                  className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                                  style={{ color: 'var(--accent-coral-solid)' }}
                                >
                                  <Trash2 size={13} />
                                  <span>删除</span>
                                </button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Minimalist Bottom Account & Settings Bar (Reference Image 1) */}
      <div
        className="flex h-[56px] shrink-0 items-center justify-between gap-2.5 px-4"
        style={{ borderTop: '1px solid var(--border-subtle)' }}
      >
        <button
          type="button"
          onClick={(event) => { event.currentTarget.focus(); openSettings('account'); }}
          className="flex min-w-0 flex-1 items-center gap-2.5 rounded-[10px] py-1 pr-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
        >
          <UserAvatar name={displayName} avatarUrl={user?.avatar_url} size={32} />
          <span
            className="truncate text-[14px] font-medium"
            style={{ color: 'var(--fg-primary)' }}
          >
            {displayName}
          </span>
        </button>

        <button
          type="button"
          data-testid="sidebar-settings-btn"
          onClick={(event) => { event.currentTarget.focus(); openSettings('general'); }}
          title="系统设置"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-secondary)' }}
          aria-label="系统设置"
        >
          <Settings size={17} strokeWidth={1.7} />
        </button>
      </div>
    </div>
  );
}
