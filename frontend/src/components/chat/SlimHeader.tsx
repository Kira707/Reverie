import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Copy,
  Menu,
  MoreVertical,
  PanelLeftOpen,
  PanelRightOpen,
  Pencil,
  Pin,
  PinOff,
  Square,
  Trash2,
} from 'lucide-react';
import { useIsMobile } from '@/components/layout/ThreePaneShell';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ProjectOut, SessionDetailOut } from '@/types/api';

interface SlimHeaderProps {
  project: ProjectOut | null;
  session: SessionDetailOut | null;
  waterlinePct?: number;
  parentSessionTitle?: string | null;
  onSelectParentSession?: (parentId: string) => void;
}

/**
 * Borderless Minimalist Center Header aligned with Reference Image 2:
 * - No bottom divider line.
 * - Left: expand-left icon (only when left sidebar collapsed) + Breadcrumb "项目名 / 会话名".
 * - Right: ⋮ session menu (Rename / Pin / Duplicate / Delete) + expand-right icon (only when right sidebar collapsed).
 */
export function SlimHeader({
  project,
  session,
  waterlinePct = 0,
  parentSessionTitle,
  onSelectParentSession,
}: SlimHeaderProps) {
  const isMobile = useIsMobile();
  const { leftOpen, toggleLeft, rightOpen, toggleRight, showToast } = useUiStore();
  const {
    isStreaming,
    interruptActiveTurn,
    updateSessionMeta,
    duplicateSession,
    deleteSession,
  } = useSessionStore();

  const [menuOpen, setMenuOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  const commitRename = async () => {
    const trimmed = titleDraft.trim();
    setRenaming(false);
    if (!session || !trimmed || trimmed === session.title) return;
    try {
      await updateSessionMeta(session.id, { title: trimmed });
      showToast('已更新会话标题', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const handleTogglePin = async () => {
    if (!session) return;
    setMenuOpen(false);
    try {
      const updated = await updateSessionMeta(session.id, { is_pinned: !session.is_pinned });
      showToast(updated.is_pinned ? '已置顶当前会话' : '已取消置顶', 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '操作失败', 'error');
    }
  };

  const handleDuplicate = async () => {
    if (!session) return;
    setMenuOpen(false);
    try {
      await duplicateSession(session.id);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '复制会话失败', 'error');
    }
  };

  const handleDelete = async () => {
    if (!session) return;
    setMenuOpen(false);
    const ok = window.confirm(`确定删除会话「${session.title}」吗？`);
    if (!ok) return;
    try {
      await deleteSession(session.id);
      showToast('已删除会话', 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const clampedPct = Math.max(0, Math.min(100, Math.round(waterlinePct)));
  const parentId = session?.parent_id;
  const parentNavigation = parentId && onSelectParentSession && (
    <button type="button" onClick={() => onSelectParentSession(parentId)}
      className="flex h-8 min-w-0 items-center gap-1.5 rounded-[8px] px-2 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
      title={parentSessionTitle ? `返回父会话 · ${parentSessionTitle}` : '返回父会话'}
      style={{ color: 'var(--fg-iris)' }}>
      <ArrowLeft size={13} className="shrink-0" aria-hidden="true" />
      <span className="shrink-0">返回父会话</span>
      {parentSessionTitle && <span className="max-w-[120px] truncate text-[var(--fg-secondary)]">{parentSessionTitle}</span>}
    </button>
  );

  if (isMobile) {
    return (
      <header
        data-testid="mobile-slim-header"
        className="flex h-[48px] shrink-0 items-center justify-between gap-2 px-3"
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <button
            type="button"
            data-testid="mobile-menu-btn"
            onClick={(event) => { event.currentTarget.focus(); toggleLeft(); }}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="打开导航菜单"
          >
            <Menu size={17} />
          </button>

          {parentNavigation || (session ? (
            <div className="flex min-w-0 items-center gap-1.5 text-[13.5px]">
              <span className="max-w-[96px] truncate font-semibold" style={{ color: 'var(--fg-primary)' }}>
                {project?.name ?? 'Reverie'}
              </span>
              <span style={{ color: 'var(--fg-placeholder)' }}>/</span>
              <span className="truncate" style={{ color: 'var(--fg-muted)' }}>
                {session.title}
              </span>
            </div>
          ) : (
            <span className="text-[13.5px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
              {project?.name ?? 'Reverie'}
            </span>
          ))}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {isStreaming && (
            <button
              type="button"
              data-testid="mobile-interrupt-btn"
              onClick={() => void interruptActiveTurn()}
              className="flex h-7 items-center gap-1 rounded-[8px] px-2 text-[11.5px] font-medium text-white"
              style={{ backgroundColor: 'var(--accent-coral-solid)' }}
            >
              <Square size={10} fill="currentColor" />
              <span>停止</span>
            </button>
          )}
          {clampedPct > 0 && (
            <span
              className="tabular-nums px-1.5 text-[11.5px]"
              style={{ color: 'var(--fg-muted)' }}
            >
              {clampedPct}%
            </span>
          )}
          <button
            type="button"
            data-testid="mobile-inspector-btn"
            onClick={(event) => { event.currentTarget.focus(); toggleRight(); }}
            className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: rightOpen ? 'var(--accent-cobalt-solid)' : 'var(--fg-secondary)' }}
            aria-label="打开侧边面板"
          >
            <PanelRightOpen size={17} strokeWidth={1.7} />
          </button>
        </div>
      </header>
    );
  }

  return (
    <header
      data-testid="center-slim-header"
      className="flex h-[52px] shrink-0 items-center justify-between gap-3 px-5"
    >
      {/* Left: Seamless Expand-Left icon when collapsed + Project / Session Breadcrumb */}
      <div className="flex min-w-0 items-center gap-2">
        {!leftOpen && (
          <button
            type="button"
            data-testid="header-expand-left-btn"
            onClick={toggleLeft}
            title="展开左侧栏"
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="展开左侧栏"
          >
            <PanelLeftOpen size={17} strokeWidth={1.7} />
          </button>
        )}

        {parentNavigation}

        {session && (
          <div className="flex min-w-0 items-center gap-2 text-[14px]">
            <span
              className="max-w-[180px] shrink-0 truncate font-semibold"
              style={{ color: 'var(--fg-primary)' }}
            >
              {project?.name ?? '默认文件夹'}
            </span>
            <span style={{ color: 'var(--fg-placeholder)' }}>/</span>
            {renaming ? (
              <input
                type="text"
                autoFocus
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={() => void commitRename()}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void commitRename();
                  if (e.key === 'Escape') setRenaming(false);
                }}
                className="w-[240px] rounded-[7px] px-2 py-0.5 text-[14px] outline-none"
                style={{
                  backgroundColor: 'var(--bg-surface)',
                  boxShadow: '0 0 0 1.5px var(--accent-cobalt-solid)',
                }}
              />
            ) : (
              <span
                className="truncate"
                style={{ color: 'var(--fg-muted)' }}
                title={session.title}
              >
                {session.title}
              </span>
            )}
          </div>
        )}
      </div>

      {/* Right: Overflow ⋮ Session Menu + Seamless Expand-Right Icon (moves into RightSidebar when open) */}
      <div className="flex shrink-0 items-center gap-1">
        {session && (
          <div ref={menuRef} className="relative">
            <button
              type="button"
              data-testid="header-session-menu-btn"
              onClick={() => setMenuOpen((v) => !v)}
              title="会话操作"
              className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
              aria-label="会话更多菜单"
            >
              <MoreVertical size={17} strokeWidth={1.7} />
            </button>

            {menuOpen && (
              <div
                data-testid="header-session-menu"
                className="optical-popover absolute right-0 top-9 z-40 w-40 rounded-[12px] p-1 text-[13px]"
              >
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    setTitleDraft(session.title);
                    setRenaming(true);
                  }}
                  className="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
                >
                  <Pencil size={14} style={{ color: 'var(--fg-secondary)' }} />
                  <span>重命名</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleTogglePin()}
                  className="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
                >
                  {session.is_pinned ? (
                    <PinOff size={14} style={{ color: 'var(--fg-secondary)' }} />
                  ) : (
                    <Pin size={14} style={{ color: 'var(--fg-secondary)' }} />
                  )}
                  <span>{session.is_pinned ? '取消置顶' : '置顶'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleDuplicate()}
                  className="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
                >
                  <Copy size={14} style={{ color: 'var(--fg-secondary)' }} />
                  <span>复制</span>
                </button>
                <div
                  className="my-1 border-t"
                  style={{ borderColor: 'var(--border-subtle)' }}
                />
                <button
                  type="button"
                  onClick={() => void handleDelete()}
                  className="flex w-full items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--accent-coral-solid)' }}
                >
                  <Trash2 size={14} />
                  <span>删除</span>
                </button>
              </div>
            )}
          </div>
        )}

        {!rightOpen && (
          <button
            type="button"
            data-testid="header-expand-right-btn"
            onClick={toggleRight}
            title="展开右侧栏"
            className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="展开右侧栏"
          >
            <PanelRightOpen size={17} strokeWidth={1.7} />
          </button>
        )}
      </div>
    </header>
  );
}
