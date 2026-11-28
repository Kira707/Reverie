import { Activity, FolderOpen, Layers, Puzzle, X } from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import type { FileEntry, StructuredPromptViewOut } from '@/types/api';
import type { AnnotatedEvent, InspectorTab, PreviewAnchor } from '@/types/ui';
import { EventLogTab } from './EventLogTab';
import { PromptBlocksTab } from './PromptBlocksTab';
import { SkillsMcpTab } from './SkillsMcpTab';
import { WorkspacePreviewTab } from './WorkspacePreviewTab';

interface InspectorPanelProps {
  projectId: string | null;
  promptView: StructuredPromptViewOut | null;
  loadingPromptView: boolean;
  cumulativeCostUsd: number;
  annotatedEvents: AnnotatedEvent[];
  eventsHasMore: boolean;
  eventsTotalCount: number;
  loadingOlderEvents: boolean;
  projectFiles: FileEntry[];
  previewAnchor: PreviewAnchor | null;
  onRefreshPromptView: () => void;
  onRefreshFiles: () => void;
  onLoadOlderEvents: () => void;
  onForkAtSeq: (seq: number) => void;
  onCreateSessionWithPreset: (presetId: string, presetName: string) => void;
}

const TABS: Array<{ id: InspectorTab; label: string; icon: typeof Layers }> = [
  { id: 'prompt', label: 'Prompt 积木', icon: Layers },
  { id: 'events', label: '事件流', icon: Activity },
  { id: 'files', label: '文件与产物', icon: FolderOpen },
  { id: 'skills', label: '技能与扩展', icon: Puzzle },
];

export function InspectorPanel({
  projectId,
  promptView,
  loadingPromptView,
  cumulativeCostUsd,
  annotatedEvents,
  eventsHasMore,
  eventsTotalCount,
  loadingOlderEvents,
  projectFiles,
  previewAnchor,
  onRefreshPromptView,
  onRefreshFiles,
  onLoadOlderEvents,
  onForkAtSeq,
  onCreateSessionWithPreset,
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
                data-inspector-tab={t.id}
                onClick={() => setInspectorTab(t.id)}
                className="flex h-[32px] min-w-0 items-center gap-1 rounded-[6px] px-2 text-[11.5px] font-medium transition-colors"
                style={{
                  backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                  boxShadow: active ? 'var(--bevel-specular)' : 'none',
                  color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                }}
              >
                <Icon
                  size={13}
                  className="shrink-0"
                  style={{ color: active ? 'var(--mode-accent)' : undefined }}
                />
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
          <WorkspacePreviewTab
            projectId={projectId}
            projectFiles={projectFiles}
            previewAnchor={previewAnchor}
            onRefreshFiles={onRefreshFiles}
          />
        )}

        {inspectorTab === 'skills' && (
          <SkillsMcpTab onCreateSessionWithPreset={onCreateSessionWithPreset} />
        )}
      </div>
    </div>
  );
}
