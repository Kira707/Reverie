import { useEffect, useMemo, useState } from 'react';
import { Folder, MessageSquare, Search, X } from 'lucide-react';
import { searchSessionsApi } from '@/api/client';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { formatRelativeTime } from '@/core/formatTime';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { SessionSearchHit } from '@/types/api';

interface GlobalSearchModalProps {
  onSelectSession: (sessionId: string, projectId: string) => void;
  onSelectProject: (projectId: string) => void;
}

const SOURCE_LABEL = { title: '标题', user: '用户', assistant: '助手' };
type SearchRow = Omit<SessionSearchHit, 'source' | 'snippet'> &
  Partial<Pick<SessionSearchHit, 'source' | 'snippet'>>;
type SearchResult = { query: string } & (
  { status: 'success'; hits: SessionSearchHit[] } | { status: 'error' }
);

function HighlightedSnippet({ text, query }: { text: string; query: string }) {
  const normalized = query.trim().replace(/\s+/g, ' ');
  const escaped = normalized.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&');
  return text.split(new RegExp(`(${escaped})`, 'giu')).map((segment, index) => (
    index % 2 === 0 ? segment : (
      <mark key={index} className="rounded-[var(--r-xs)] bg-[var(--accent-cobalt-soft)] text-[var(--fg-primary)]">
        {segment}
      </mark>
    )
  ));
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
  const [searchResult, setSearchResult] = useState<SearchResult | null>(null);
  const [retry, setRetry] = useState(0);
  const keyword = query.trim();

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
      setSearchResult(null);
    }
  }, [globalSearchOpen]);

  useEffect(() => {
    if (!globalSearchOpen || !keyword) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const hits = await searchSessionsApi(keyword, controller.signal);
        if (!controller.signal.aborted) {
          setSearchResult({ query: keyword, status: 'success', hits });
        }
      } catch {
        if (!controller.signal.aborted) {
          setSearchResult({ query: keyword, status: 'error' });
        }
      }
    }, 220);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [globalSearchOpen, keyword, retry]);

  const recentSessions = useMemo(() => (
    projectTree.flatMap((project) => project.sessions.map((session): SearchRow => ({
      session_id: session.id,
      project_id: project.id,
      project_name: project.name,
      title: session.title,
      updated_at: session.updated_at,
    }))).sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at)).slice(0, 20)
  ), [projectTree]);
  const projects = projectTree.filter((project) => project.name.toLowerCase().includes(keyword.toLowerCase())).slice(0, 8);
  const currentResult = searchResult?.query === keyword ? searchResult : null;
  const sessions: SearchRow[] = keyword
    ? currentResult?.status === 'success' ? currentResult.hits : []
    : recentSessions;
  const searchPending = Boolean(keyword) && !currentResult;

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
            onChange={(e) => {
              if (e.target.value.trim() !== keyword) setSearchResult(null);
              setQuery(e.target.value);
            }}
            maxLength={200}
            placeholder="搜索项目、会话标题或消息正文…"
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
          <div className="space-y-3">
            {searchPending && (
              <p role="status" className="py-6 text-center text-[13px] text-[var(--fg-muted)]">正在搜索会话…</p>
            )}
            {keyword && currentResult?.status === 'error' && (
              <div className="py-6 text-center text-[13px] text-[var(--fg-muted)]">
                <p role="status">搜索失败，请重试</p>
                <button
                  type="button"
                  onClick={() => {
                    setSearchResult(null);
                    setRetry((value) => value + 1);
                  }}
                  className="mt-1.5 rounded-lg px-2.5 py-1 text-[var(--fg-secondary)] hover:bg-[var(--hover-wash)]"
                >
                  重试
                </button>
              </div>
            )}
            {currentResult?.status !== 'error' && !searchPending && sessions.length === 0 &&
              (keyword || projects.length === 0) && (
                <p role="status" className="py-6 text-center text-[13px] text-[var(--fg-muted)]">
                  {keyword ? '未找到匹配的会话' : '暂无近期会话'}
                </p>
              )}
            {sessions.length > 0 && (
              <div>
                <div
                  className="px-2.5 pb-1 text-[11.5px] font-medium"
                  style={{ color: 'var(--fg-muted)' }}
                >
                  {keyword ? '匹配会话' : '近期会话'}
                </div>
                <div className="space-y-0.5">
                  {sessions.map((session) => (
                    <button
                      key={session.session_id}
                      type="button"
                      onClick={() => {
                        setGlobalSearchOpen(false);
                        onSelectSession(session.session_id, session.project_id);
                      }}
                      className="flex w-full items-start justify-between gap-3 rounded-[10px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)] focus-visible:outline focus-visible:outline-[var(--accent-cobalt-solid)]"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-2.5">
                        <MessageSquare
                          size={15}
                          className="mt-0.5 shrink-0"
                          style={{ color: 'var(--fg-muted)' }}
                        />
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="truncate text-[13.5px] text-[var(--fg-primary)]">{session.title}</span>
                            {session.source && (
                              <span className="shrink-0 rounded-[var(--r-xs)] bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[11.5px] text-[var(--fg-secondary)]">
                                {SOURCE_LABEL[session.source]}
                              </span>
                            )}
                          </div>
                          <div
                            className="truncate text-[11.5px]"
                            style={{ color: 'var(--fg-muted)' }}
                          >
                            {session.project_name}
                          </div>
                          {session.snippet && (
                            <p className="mt-1 break-words text-[12px] leading-relaxed text-[var(--fg-secondary)]">
                              <HighlightedSnippet text={session.snippet} query={keyword} />
                            </p>
                          )}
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

            {projects.length > 0 && (
              <div>
                <div
                  className="px-2.5 pb-1 text-[11.5px] font-medium"
                  style={{ color: 'var(--fg-muted)' }}
                >
                  项目文件夹
                </div>
                <div className="space-y-0.5">
                  {projects.map((proj) => (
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
                        {proj.sessions.length} 个会话
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </AccessibleDialog>
  );
}
