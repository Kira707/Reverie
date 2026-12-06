import { useEffect, useMemo, useState } from 'react';
import { Folder, MessageSquare, Search, X } from 'lucide-react';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { formatRelativeTime } from '@/core/formatTime';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { SessionOut } from '@/types/api';

interface GlobalSearchModalProps {
  onSelectSession: (session: SessionOut) => void;
  onSelectProject: (projectId: string) => void;
}

/**
 * Floating global search palette triggered by the top-left magnifying glass or Ctrl/Cmd+K.
 */
export function GlobalSearchModal({
  onSelectSession,
  onSelectProject,
}: GlobalSearchModalProps) {
  const { globalSearchOpen, setGlobalSearchOpen } = useUiStore();
  const { projectTree } = useProjectStore();
  const [query, setQuery] = useState('');

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        if (!globalSearchOpen && document.activeElement?.closest('[aria-modal="true"]')) return;
        e.preventDefault();
        setGlobalSearchOpen(!globalSearchOpen);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [globalSearchOpen, setGlobalSearchOpen]);

  useEffect(() => {
    if (globalSearchOpen) {
      setQuery('');
    }
  }, [globalSearchOpen]);

  const results = useMemo(() => {
    const kw = query.trim().toLowerCase();
    const matchedProjects: Array<{ id: string; name: string; count: number }> = [];
    const matchedSessions: Array<{ session: SessionOut; projectName: string }> = [];

    for (const proj of projectTree) {
      if (!kw || proj.name.toLowerCase().includes(kw)) {
        matchedProjects.push({
          id: proj.id,
          name: proj.name,
          count: proj.sessions.length,
        });
      }
      for (const s of proj.sessions) {
        if (
          !kw ||
          s.title.toLowerCase().includes(kw) ||
          proj.name.toLowerCase().includes(kw)
        ) {
          matchedSessions.push({ session: s, projectName: proj.name });
        }
      }
    }

    return {
      projects: matchedProjects.slice(0, 8),
      sessions: matchedSessions.slice(0, 20),
    };
  }, [projectTree, query]);

  if (!globalSearchOpen) return null;

  return (
    <AccessibleDialog
      data-testid="global-search-modal"
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/25 px-4 pt-[12vh] backdrop-blur-[3px]"
      aria-label="全局搜索"
      onClose={() => setGlobalSearchOpen(false)}
    >
      <div
        className="optical-popover w-full max-w-[540px] overflow-hidden rounded-[18px]"
        onClick={(e) => e.stopPropagation()}
      >
        <div
          className="flex items-center gap-3 px-4 py-3.5"
          style={{ borderBottom: '1px solid var(--border-subtle)' }}
        >
          <Search size={17} style={{ color: 'var(--fg-muted)' }} />
          <input
            type="text"
            data-dialog-focus
            aria-label="搜索项目或历史会话"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索项目或历史会话…"
            className="min-w-0 flex-1 bg-transparent text-[14.5px] outline-none placeholder:text-[var(--fg-placeholder)]"
          />
          <button
            type="button"
            onClick={() => setGlobalSearchOpen(false)}
            className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="关闭搜索"
          >
            <X size={15} />
          </button>
        </div>

        <div className="rev-scroll max-h-[380px] overflow-y-auto p-2.5">
          {results.sessions.length === 0 && results.projects.length === 0 ? (
            <div className="py-10 text-center text-[13px]" style={{ color: 'var(--fg-muted)' }}>
              未找到匹配的项目或会话
            </div>
          ) : (
            <div className="space-y-3">
              {results.sessions.length > 0 && (
                <div>
                  <div
                    className="px-2.5 pb-1 text-[11.5px] font-medium"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    会话任务
                  </div>
                  <div className="space-y-0.5">
                    {results.sessions.map(({ session, projectName }) => (
                      <button
                        key={session.id}
                        type="button"
                        onClick={() => {
                          setGlobalSearchOpen(false);
                          onSelectSession(session);
                        }}
                        className="flex w-full items-center justify-between gap-3 rounded-[10px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <MessageSquare
                            size={15}
                            className="shrink-0"
                            style={{ color: 'var(--fg-muted)' }}
                          />
                          <div className="min-w-0">
                            <div
                              className="truncate text-[13.5px]"
                              style={{ color: 'var(--fg-primary)' }}
                            >
                              {session.title}
                            </div>
                            <div
                              className="truncate text-[11.5px]"
                              style={{ color: 'var(--fg-muted)' }}
                            >
                              {projectName}
                            </div>
                          </div>
                        </div>
                        <span
                          className="tabular-nums shrink-0 text-[11.5px]"
                          style={{ color: 'var(--fg-muted)' }}
                        >
                          {formatRelativeTime(session.updated_at)}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {results.projects.length > 0 && (
                <div>
                  <div
                    className="px-2.5 pb-1 text-[11.5px] font-medium"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    项目文件夹
                  </div>
                  <div className="space-y-0.5">
                    {results.projects.map((proj) => (
                      <button
                        key={proj.id}
                        type="button"
                        onClick={() => {
                          setGlobalSearchOpen(false);
                          onSelectProject(proj.id);
                        }}
                        className="flex w-full items-center justify-between gap-3 rounded-[10px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <Folder
                            size={15}
                            className="shrink-0"
                            style={{ color: 'var(--fg-secondary)' }}
                          />
                          <span
                            className="truncate text-[13.5px]"
                            style={{ color: 'var(--fg-primary)' }}
                          >
                            {proj.name}
                          </span>
                        </div>
                        <span
                          className="tabular-nums text-[11.5px]"
                          style={{ color: 'var(--fg-muted)' }}
                        >
                          {proj.count} 个会话
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </AccessibleDialog>
  );
}
