import { Activity, FileCode2, FolderOpen, Layers, Puzzle, X } from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import type { FileEntry, StructuredPromptViewOut } from '@/types/api';
import type { AnnotatedEvent, InspectorTab } from '@/types/ui';
import { EventLogTab } from './EventLogTab';
import { PromptBlocksTab } from './PromptBlocksTab';

interface InspectorPanelProps {
  promptView: StructuredPromptViewOut | null;
  loadingPromptView: boolean;
  cumulativeCostUsd: number;
  annotatedEvents: AnnotatedEvent[];
  eventsHasMore: boolean;
  eventsTotalCount: number;
  loadingOlderEvents: boolean;
  projectFiles: FileEntry[];
  onRefreshPromptView: () => void;
  onLoadOlderEvents: () => void;
  onForkAtSeq: (seq: number) => void;
}

const TABS: Array<{ id: InspectorTab; label: string; icon: typeof Layers }> = [
  { id: 'prompt', label: 'Prompt 积木', icon: Layers },
  { id: 'events', label: '事件流', icon: Activity },
  { id: 'files', label: '文件', icon: FolderOpen },
  { id: 'skills', label: '扩展', icon: Puzzle },
];

export function InspectorPanel({
  promptView,
  loadingPromptView,
  cumulativeCostUsd,
  annotatedEvents,
  eventsHasMore,
  eventsTotalCount,
  loadingOlderEvents,
  projectFiles,
  onRefreshPromptView,
  onLoadOlderEvents,
  onForkAtSeq,
}: InspectorPanelProps) {
  const { inspectorTab, setInspectorTab, setRightOpen } = useUiStore();

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* 48px Tab Header */}
      <div
        className="flex h-[48px] shrink-0 items-center justify-between gap-1 px-2"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="flex min-w-0 flex-1 items-center gap-0.5">
          {TABS.map((t) => {
            const Icon = t.icon;
            const active = inspectorTab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => setInspectorTab(t.id)}
                className="flex h-[32px] items-center gap-1.5 rounded-[6px] px-2 text-[12px] font-medium transition-colors"
                style={{
                  backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                  boxShadow: active ? 'var(--bevel-specular)' : 'none',
                  color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                }}
              >
                <Icon size={13} style={{ color: active ? 'var(--mode-accent)' : undefined }} />
                <span className="truncate">{t.label}</span>
              </button>
            );
          })}
        </div>

        <button
          type="button"
          onClick={() => setRightOpen(false)}
          title="收起检查器"
          aria-label="收起检查器"
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-muted)' }}
        >
          <X size={14} />
        </button>
      </div>

      {/* Tab Body */}
      <div className="min-h-0 flex-1 overflow-hidden">
        {inspectorTab === 'prompt' && (
          <PromptBlocksTab
            promptView={promptView}
            loading={loadingPromptView}
            cumulativeCostUsd={cumulativeCostUsd}
            onRefresh={onRefreshPromptView}
          />
        )}

        {inspectorTab === 'events' && (
          <EventLogTab
            annotatedEvents={annotatedEvents}
            eventsHasMore={eventsHasMore}
            eventsTotalCount={eventsTotalCount}
            loadingOlderEvents={loadingOlderEvents}
            onLoadOlderEvents={onLoadOlderEvents}
            onForkAtSeq={onForkAtSeq}
          />
        )}

        {inspectorTab === 'files' && (
          <div className="rev-scroll h-full space-y-3 overflow-y-auto p-3.5">
            <div className="optical-card rounded-[10px] p-3">
              <div className="flex items-center justify-between text-[12px] font-medium">
                <span>Workspace Files</span>
                <span className="tabular-nums font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  {projectFiles.filter((f) => !f.is_dir).length} files
                </span>
              </div>
              <div className="mt-2 space-y-1">
                {projectFiles.filter((f) => !f.is_dir).length === 0 ? (
                  <div className="py-3 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
                    当前工作区暂无文件
                  </div>
                ) : (
                  projectFiles
                    .filter((f) => !f.is_dir)
                    .map((f) => (
                      <div
                        key={f.path}
                        className="flex items-center justify-between gap-2 rounded-[6px] px-2 py-1.5 text-[12px]"
                        style={{ backgroundColor: 'var(--bg-tonal-0)' }}
                      >
                        <span className="flex min-w-0 items-center gap-1.5 truncate font-mono">
                          <FileCode2 size={12} style={{ color: 'var(--accent-cobalt-solid)' }} />
                          <span className="truncate">{f.path}</span>
                        </span>
                        <span className="tabular-nums shrink-0 font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                          {(f.size_bytes / 1024).toFixed(1)} KB
                        </span>
                      </div>
                    ))
                )}
              </div>
            </div>
            <div
              className="rounded-[8px] px-3 py-2 text-[11.5px]"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-subtle)',
                color: 'var(--fg-muted)',
              }}
            >
              M2 将接入 Mini Omni Viewer，支持 .parsed/ 学术文档定位、PNG/SVG 缩放与安全 HTML 沙箱预览。
            </div>
          </div>
        )}

        {inspectorTab === 'skills' && (
          <div className="p-4">
            <div className="optical-card rounded-[10px] p-4 text-[12.5px]">
              <div className="font-semibold">技能与 MCP 扩展面板（M2 里程碑）</div>
              <p className="mt-1.5 text-[12px] leading-relaxed" style={{ color: 'var(--fg-muted)' }}>
                当前 M1 已锁定核心事件溯源闭环、Prompt 积木冻结区检视与无损分支回滚。Skills 热扫描、MCP
                Bridges 动态工具挂载与 Hybrid RAG 调试台将在 M2 阶段完整接入。
              </p>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
