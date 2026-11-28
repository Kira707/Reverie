import {
  Layers,
  Maximize2,
  Minimize2,
  PanelRightClose,
  Plus,
  Puzzle,
  X,
} from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import { ExtensionsTab } from './ExtensionsTab';
import { FileTypeIcon } from './FileTypeIcon';
import { TurnTraceTab } from './TurnTraceTab';
import { WorkspaceFilePane } from './WorkspaceFilePane';

interface RightSidebarProps {
  projectId: string | null;
  projectName: string;
  sessionId: string | null;
}

/**
 * Dynamic Tabbed Right Sidebar strictly aligned with Reference Image 3:
 * - No fixed 4-tab bar, no "Inspector" text, no redundant × button.
 * - Top bar shows open file tabs + on-demand closable feature tabs (技能与扩展 / 请求明细) + "+" button.
 * - Top-right has exactly two icons: Fullscreen expand & Collapse Right Sidebar (seamlessly moves to center header when closed).
 */
export function RightSidebar({
  projectId,
  projectName,
  sessionId,
}: RightSidebarProps) {
  const {
    rightTabs,
    activeRightTabId,
    rightFullscreen,
    setActiveRightTab,
    closeRightTab,
    setRightFileTreeOpen,
    toggleRightFullscreen,
    toggleRight,
  } = useUiStore();

  const activeTab =
    rightTabs.find((t) => t.id === activeRightTabId) ??
    rightTabs[rightTabs.length - 1] ??
    null;

  return (
    <div
      data-testid="right-sidebar"
      className="flex h-full flex-col overflow-hidden"
      style={{ backgroundColor: 'var(--bg-surface)' }}
    >
      {/* Dynamic Multi-Tab Strip (Reference Image 3) */}
      <div
        className="flex h-[44px] shrink-0 items-center justify-between gap-2 px-2.5"
        style={{
          backgroundColor: 'var(--bg-tab-bar)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="rev-scroll flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
          {rightTabs.length === 0 ? (
            <span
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
            rightTabs.map((tab) => {
              const isActive = activeTab?.id === tab.id;
              return (
                <div
                  key={tab.id}
                  data-testid={`right-tab-${tab.kind}`}
                  className="group flex h-[30px] max-w-[180px] shrink-0 items-center gap-1.5 rounded-[8px] pl-2.5 pr-1.5 text-[12.5px] transition-colors"
                  style={{
                    backgroundColor: isActive ? 'var(--bg-surface)' : 'transparent',
                    color: isActive ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    boxShadow: isActive ? '0 1px 3px rgba(15, 23, 42, 0.06)' : 'none',
                  }}
                >
                  <button
                    type="button"
                    onClick={() => setActiveRightTab(tab.id)}
                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                  >
                    {tab.kind === 'file' ? (
                      <FileTypeIcon name={tab.title} size={14} />
                    ) : tab.kind === 'extensions' ? (
                      <Puzzle size={13} style={{ color: 'var(--accent-iris-solid)' }} />
                    ) : (
                      <Layers size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />
                    )}
                    <span className="truncate font-medium">{tab.title}</span>
                  </button>

                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      closeRightTab(tab.id);
                    }}
                    title="关闭标签页"
                    className="flex h-4 w-4 shrink-0 items-center justify-center rounded opacity-60 transition-opacity hover:bg-[var(--hover-wash-strong)] hover:opacity-100"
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
            onClick={() => {
              // Switch to workspace file view & ensure file tree is visible
              const fileTab = rightTabs.find((t) => t.kind === 'file');
              if (fileTab) {
                setActiveRightTab(fileTab.id);
              } else if (activeTab && activeTab.kind !== 'file') {
                setActiveRightTab('__workspace__');
              }
              setRightFileTreeOpen(true);
            }}
            title="浏览工作区文件"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="打开工作区文件浏览"
          >
            <Plus size={14} />
          </button>
        </div>

        {/* Top-Right Controls: Fullscreen Toggle + Seamless Collapse Right Sidebar */}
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
      {activeTab?.kind === 'extensions' ? (
        <ExtensionsTab />
      ) : activeTab?.kind === 'trace' ? (
        <TurnTraceTab sessionId={sessionId} initialTurnIndex={activeTab.turnIndex} />
      ) : (
        <WorkspaceFilePane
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
