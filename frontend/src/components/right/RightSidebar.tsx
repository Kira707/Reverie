import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  FolderOpen,
  Layers,
  Maximize2,
  Minimize2,
  PanelRightClose,
  Plus,
  Puzzle,
  Sparkles,
  X,
} from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import { ExtensionsTab } from './ExtensionsTab';
import { FileTypeIcon } from './FileTypeIcon';
import { TurnTraceTab } from './TurnTraceTab';
import { WorkspaceFilePane } from './WorkspaceFilePane';
import { FilePreviewRequest } from './filePreviewRequest';

interface RightSidebarProps {
  projectId: string | null;
  projectName: string;
  sessionId: string | null;
  contextRevision?: number;
  previewRequest?: FilePreviewRequest;
}

const FALLBACK_SCOPE = '__default__';

/**
 * Dynamic Per-Project Tabbed Right Sidebar:
 * - Strictly isolated tabs per projectId (USR-15): switching projects never leaks tabs.
 * - Drag-and-drop horizontal tab reordering with 2px optical insertion guide (USR-07).
 * - "+" opens a blank Launcher tab with 3 clear entry cards: 文件区 / 技能与扩展 / 请求明细 (USR-16).
 */
export function RightSidebar({
  projectId,
  projectName,
  sessionId,
  contextRevision,
  previewRequest: externalPreviewRequest,
}: RightSidebarProps) {
  const {
    rightTabsByProject,
    activeRightTabIdByProject,
    rightFullscreen,
    setActiveRightTab,
    closeRightTab,
    openLauncherTab,
    replaceLauncherTab,
    reorderRightTabs,
    toggleRightFullscreen,
    toggleRight,
  } = useUiStore();

  const scope = projectId || FALLBACK_SCOPE;
  const rightTabs = useMemo(
    () => rightTabsByProject[scope] ?? [],
    [rightTabsByProject, scope],
  );
  const activeRightTabId = activeRightTabIdByProject[scope] ?? null;

  const [fallbackPreviewRequest] = useState(() => new FilePreviewRequest());
  const previewRequest = externalPreviewRequest ?? fallbackPreviewRequest;
  const [pathHint, setPathHint] = useState<{ value: string; top: number; scope: string } | null>(null);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [dropIndicator, setDropIndicator] = useState<{
    index: number;
    side: 'before' | 'after';
  } | null>(null);

  const activeTab =
    rightTabs.find((t) => t.id === activeRightTabId) ??
    rightTabs[rightTabs.length - 1] ??
    null;

  const handleDragStart = (e: React.DragEvent<HTMLDivElement>, idx: number) => {
    setDragIndex(idx);
    e.dataTransfer.effectAllowed = 'move';
    try {
      e.dataTransfer.setData('text/plain', String(idx));
    } catch {
      // Ignore restricted drag environments
    }
  };

  const handleDragOver = (e: React.DragEvent<HTMLDivElement>, idx: number) => {
    if (dragIndex === null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const rect = e.currentTarget.getBoundingClientRect();
    const side: 'before' | 'after' =
      e.clientX < rect.left + rect.width / 2 ? 'before' : 'after';
    if (!dropIndicator || dropIndicator.index !== idx || dropIndicator.side !== side) {
      setDropIndicator({ index: idx, side });
    }
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>, idx: number) => {
    e.preventDefault();
    const rawTransfer = e.dataTransfer.getData('text/plain');
    const parsedFrom =
      dragIndex !== null
        ? dragIndex
        : rawTransfer !== '' && !Number.isNaN(Number(rawTransfer))
          ? Number(rawTransfer)
          : null;
    if (parsedFrom === null || parsedFrom === idx) {
      setDragIndex(null);
      setDropIndicator(null);
      return;
    }
    reorderRightTabs(parsedFrom, idx, scope);
    setDragIndex(null);
    setDropIndicator(null);
  };

  const handleDragEnd = () => {
    setDragIndex(null);
    setDropIndicator(null);
  };

  return (
    <div
      data-testid="right-sidebar"
      data-project-scope={scope}
      onFocus={(event) => {
        const target = (event.target as HTMLElement).closest<HTMLElement>('[data-path-hint]');
        if (!target?.dataset.pathHint || !target.matches(':focus-visible')) return;
        setPathHint({ value: target.dataset.pathHint, top: target.getBoundingClientRect().bottom, scope });
      }}
      onBlur={() => setPathHint(null)}
      onScrollCapture={() => setPathHint(null)}
      className="flex h-full flex-col overflow-hidden"
      style={{ backgroundColor: 'var(--bg-surface)' }}
    >
      {pathHint?.scope === scope && createPortal(
        <div
          aria-hidden="true"
          className="pointer-events-none fixed right-3 z-[100] max-w-[min(32rem,calc(100vw-24px))]
            rounded-lg border border-[var(--border-card)] bg-[var(--bg-surface)] px-3 py-2
            font-mono text-[12px] text-[var(--fg-primary)] [overflow-wrap:anywhere]"
          style={{ top: Math.min(pathHint.top + 5, window.innerHeight - 90), boxShadow: 'var(--shadow-card)' }}
        >
          {pathHint.value}
        </div>,
        document.body,
      )}
      {/* Dynamic Multi-Tab Strip */}
      <div
        className="flex h-[44px] shrink-0 items-center justify-between gap-2 px-2.5"
        style={{
          backgroundColor: 'var(--bg-tab-bar)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div
          data-testid="right-tab-strip"
          className="rev-scroll flex min-w-0 flex-1 items-center gap-1 overflow-x-auto py-1"
        >
          {rightTabs.length === 0 ? (
            <span
              data-testid="right-tab-empty-workspace"
              className="rounded-[8px] px-2.5 py-1 text-[13px] font-medium"
              style={{
                backgroundColor: 'var(--bg-surface)',
                color: 'var(--fg-primary)',
                boxShadow: 'var(--shadow-card)',
              }}
            >
              工作区文件
            </span>
          ) : (
            rightTabs.map((tab, idx) => {
              const isActive = activeTab?.id === tab.id;
              const isDragging = dragIndex === idx;
              const showBefore =
                dropIndicator?.index === idx &&
                dropIndicator.side === 'before' &&
                dragIndex !== idx;
              const showAfter =
                dropIndicator?.index === idx &&
                dropIndicator.side === 'after' &&
                dragIndex !== idx;

              return (
                <div
                  key={tab.id}
                  draggable
                  onDragStart={(e) => handleDragStart(e, idx)}
                  onDragOver={(e) => handleDragOver(e, idx)}
                  onDrop={(e) => handleDrop(e, idx)}
                  onDragEnd={handleDragEnd}
                  data-testid={`right-tab-${tab.kind}`}
                  data-tab-id={tab.id}
                  data-tab-index={idx}
                  className="group relative flex h-[30px] max-w-[186px] shrink-0 cursor-grab items-center gap-1.5 rounded-[8px] pl-2.5 pr-1.5 text-[12.5px] transition-all active:cursor-grabbing"
                  style={{
                    backgroundColor: isActive ? 'var(--bg-surface)' : 'transparent',
                    color: isActive ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    boxShadow: isActive ? '0 1px 3px rgba(15, 23, 42, 0.08)' : 'none',
                    opacity: isDragging ? 0.45 : 1,
                  }}
                >
                  {showBefore && (
                    <span
                      className="pointer-events-none absolute -left-[3px] top-1 bottom-1 w-[2px] rounded-full"
                      style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                    />
                  )}
                  {showAfter && (
                    <span
                      className="pointer-events-none absolute -right-[3px] top-1 bottom-1 w-[2px] rounded-full"
                      style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                    />
                  )}

                  <button
                    type="button"
                    draggable={false}
                    onClick={() => {
                      if (!isActive) previewRequest.cancelTransfer();
                      setActiveRightTab(tab.id, scope);
                    }}
                    title={tab.filePath}
                    aria-label={tab.filePath}
                    data-path-hint={tab.filePath}
                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                  >
                    {tab.kind === 'file' ? (
                      <FileTypeIcon name={tab.title} size={14} />
                    ) : tab.kind === 'extensions' ? (
                      <Puzzle size={13} style={{ color: 'var(--accent-iris-solid)' }} />
                    ) : tab.kind === 'trace' ? (
                      <Layers size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />
                    ) : (
                      <Sparkles size={13} style={{ color: 'var(--fg-muted)' }} />
                    )}
                    <span className="truncate font-medium">{tab.title}</span>
                  </button>

                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (isActive) previewRequest.cancelTransfer();
                      closeRightTab(tab.id, scope);
                    }}
                    title="关闭标签页"
                    className="flex size-6 shrink-0 items-center justify-center rounded opacity-60 transition-opacity hover:bg-[var(--hover-wash-strong)] hover:opacity-100"
                    style={{ color: 'var(--fg-muted)' }}
                    aria-label={`关闭 ${tab.title}`}
                  >
                    <X size={11} />
                  </button>
                </div>
              );
            })
          )}

          <button
            type="button"
            data-testid="right-new-tab-btn"
            onClick={() => openLauncherTab(scope)}
            title="新建标签页"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="新建标签页"
          >
            <Plus size={14} />
          </button>
        </div>

        {/* Top-Right Controls: Fullscreen Toggle + Collapse Right Sidebar */}
        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            data-testid="right-fullscreen-btn"
            onClick={toggleRightFullscreen}
            title={rightFullscreen ? '退出全屏' : '全屏放大'}
            className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label={rightFullscreen ? '退出全屏' : '全屏放大'}
          >
            {rightFullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>

          <button
            type="button"
            data-testid="right-collapse-btn"
            onClick={toggleRight}
            title="收起右侧栏"
            className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="收起右侧栏"
          >
            <PanelRightClose size={16} strokeWidth={1.7} />
          </button>
        </div>
      </div>

      {/* Active Dynamic Tab Content */}
      {activeTab?.kind === 'launcher' ? (
        <div
          data-testid="right-launcher-view"
          className="flex min-h-0 flex-1 flex-col items-center justify-center px-6 py-10"
          style={{ backgroundColor: 'var(--bg-surface)' }}
        >
          <div className="w-full max-w-[440px] space-y-5">
            <div className="text-center">
              <div
                className="text-[15px] font-semibold tracking-[-0.01em]"
                style={{ color: 'var(--fg-primary)' }}
              >
                打开工作区面板
              </div>
              <p className="mt-1 text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
                选择一个入口以在当前项目「{projectName}」中打开
              </p>
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <button
                type="button"
                data-testid="launcher-card-workspace"
                onClick={() => replaceLauncherTab(activeTab.id, 'workspace', scope)}
                className="group flex flex-col items-start rounded-[14px] p-4 text-left transition-all hover:-translate-y-[1px]"
                style={{
                  backgroundColor: 'var(--bg-rail)',
                  border: '1px solid var(--border-subtle)',
                  boxShadow: 'var(--shadow-card)',
                }}
              >
                <div
                  className="flex h-9 w-9 items-center justify-center rounded-[10px]"
                  style={{
                    backgroundColor: 'var(--accent-cobalt-soft)',
                    color: 'var(--accent-cobalt-solid)',
                  }}
                >
                  <FolderOpen size={17} strokeWidth={1.8} />
                </div>
                <div
                  className="mt-3 text-[13.5px] font-medium"
                  style={{ color: 'var(--fg-primary)' }}
                >
                  文件区
                </div>
                <div className="mt-1 text-[11.5px] leading-relaxed" style={{ color: 'var(--fg-muted)' }}>
                  浏览、编辑、上传与检索项目文件
                </div>
              </button>

              <button
                type="button"
                data-testid="launcher-card-extensions"
                onClick={() => replaceLauncherTab(activeTab.id, 'extensions', scope)}
                className="group flex flex-col items-start rounded-[14px] p-4 text-left transition-all hover:-translate-y-[1px]"
                style={{
                  backgroundColor: 'var(--bg-rail)',
                  border: '1px solid var(--border-subtle)',
                  boxShadow: 'var(--shadow-card)',
                }}
              >
                <div
                  className="flex h-9 w-9 items-center justify-center rounded-[10px]"
                  style={{
                    backgroundColor: 'var(--accent-iris-soft)',
                    color: 'var(--accent-iris-solid)',
                  }}
                >
                  <Puzzle size={17} strokeWidth={1.8} />
                </div>
                <div
                  className="mt-3 text-[13.5px] font-medium"
                  style={{ color: 'var(--fg-primary)' }}
                >
                  技能与扩展
                </div>
                <div className="mt-1 text-[11.5px] leading-relaxed" style={{ color: 'var(--fg-muted)' }}>
                  管理 Skills、MCP 工具与预设
                </div>
              </button>

              <button
                type="button"
                data-testid="launcher-card-trace"
                onClick={() => replaceLauncherTab(activeTab.id, 'trace', scope)}
                className="group flex flex-col items-start rounded-[14px] p-4 text-left transition-all hover:-translate-y-[1px]"
                style={{
                  backgroundColor: 'var(--bg-rail)',
                  border: '1px solid var(--border-subtle)',
                  boxShadow: 'var(--shadow-card)',
                }}
              >
                <div
                  className="flex h-9 w-9 items-center justify-center rounded-[10px]"
                  style={{
                    backgroundColor: 'var(--accent-emerald-soft)',
                    color: 'var(--accent-emerald-solid)',
                  }}
                >
                  <Layers size={17} strokeWidth={1.8} />
                </div>
                <div
                  className="mt-3 text-[13.5px] font-medium"
                  style={{ color: 'var(--fg-primary)' }}
                >
                  请求明细
                </div>
                <div className="mt-1 text-[11.5px] leading-relaxed" style={{ color: 'var(--fg-muted)' }}>
                  查看 Prompt 积木与工具快照
                </div>
              </button>
            </div>
          </div>
        </div>
      ) : activeTab?.kind === 'extensions' ? (
        <ExtensionsTab projectId={projectId} />
      ) : activeTab?.kind === 'trace' ? (
        <TurnTraceTab sessionId={sessionId} initialTurnIndex={activeTab.turnIndex} contextRevision={contextRevision} />
      ) : (
        <WorkspaceFilePane
          previewRequest={previewRequest}
          projectId={projectId}
          projectName={projectName}
          activeFilePath={activeTab?.kind === 'file' ? (activeTab.filePath ?? null) : null}
          highlightSpan={
            activeTab?.kind === 'file' && activeTab.startLine
              ? {
                  start: activeTab.startLine,
                  end: activeTab.endLine ?? activeTab.startLine,
                }
              : null
          }
        />
      )}
    </div>
  );
}
