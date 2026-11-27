import { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, GitBranch } from 'lucide-react';
import { EVENT_TYPES, type EventFilterCategory, type EventType } from '@/types/events';
import type { AnnotatedEvent } from '@/types/ui';

const CATEGORY_FILTERS: Array<{ id: EventFilterCategory; label: string }> = [
  { id: 'session_config', label: '会话/配置' },
  { id: 'turn_step', label: '轮次/步级' },
  { id: 'model', label: '模型交互' },
  { id: 'tool_subagent', label: '工具/子代理' },
  { id: 'context_control', label: '压缩/注入/异常' },
];

const INITIAL_VISIBLE_ROWS = 120;

function getEventBadgeStyle(type: EventType): { color: string; bg: string } {
  switch (type) {
    case EVENT_TYPES.TOOL_APPROVAL:
    case EVENT_TYPES.COMPACTION_SUMMARY:
      return { color: 'var(--accent-amber-solid)', bg: 'var(--accent-amber-soft)' };
    case EVENT_TYPES.CONTEXT_INJECTED:
    case EVENT_TYPES.TOOL_RESULT:
      return { color: 'var(--accent-emerald-solid)', bg: 'var(--accent-emerald-soft)' };
    case EVENT_TYPES.AGENT_ERROR:
    case EVENT_TYPES.TURN_ROLLED_BACK:
      return { color: 'var(--accent-coral-solid)', bg: 'var(--accent-coral-soft)' };
    case EVENT_TYPES.TOOL_CALL:
    case EVENT_TYPES.SUBAGENT_START:
    case EVENT_TYPES.SUBAGENT_END:
      return { color: 'var(--accent-iris-solid)', bg: 'var(--accent-iris-soft)' };
    case EVENT_TYPES.ASSISTANT_MESSAGE:
    case EVENT_TYPES.USER_MESSAGE:
    case EVENT_TYPES.LLM_USAGE:
      return { color: 'var(--accent-cobalt-solid)', bg: 'var(--accent-cobalt-soft)' };
    default:
      return { color: 'var(--fg-muted)', bg: 'var(--bg-tonal-0)' };
  }
}

function formatSeq(seq: number): string {
  return `#${String(seq).padStart(4, '0')}`;
}

function formatRelMs(ms: number): string {
  if (ms < 1000) return `+${ms}ms`;
  return `+${(ms / 1000).toFixed(2)}s`;
}

interface EventLogTabProps {
  annotatedEvents: AnnotatedEvent[];
  eventsHasMore: boolean;
  eventsTotalCount: number;
  loadingOlderEvents: boolean;
  onLoadOlderEvents: () => void;
  onForkAtSeq: (seq: number) => void;
}

export function EventLogTab({
  annotatedEvents,
  eventsHasMore,
  eventsTotalCount,
  loadingOlderEvents,
  onLoadOlderEvents,
  onForkAtSeq,
}: EventLogTabProps) {
  const [selectedCategories, setSelectedCategories] = useState<Set<EventFilterCategory>>(
    () => new Set(CATEGORY_FILTERS.map((c) => c.id)),
  );
  const [modelProjectedOnly, setModelProjectedOnly] = useState(false);
  const [expandedSeqs, setExpandedSeqs] = useState<Set<number>>(() => new Set());
  const [visibleLimit, setVisibleLimit] = useState(INITIAL_VISIBLE_ROWS);

  const toggleCategory = (cat: EventFilterCategory) => {
    setSelectedCategories((prev) => {
      const next = new Set(prev);
      if (next.has(cat)) {
        next.delete(cat);
      } else {
        next.add(cat);
      }
      return next;
    });
  };

  const toggleExpand = (seq: number) => {
    setExpandedSeqs((prev) => {
      const next = new Set(prev);
      if (next.has(seq)) next.delete(seq);
      else next.add(seq);
      return next;
    });
  };

  const filtered = useMemo(() => {
    return annotatedEvents.filter((item) => {
      if (!selectedCategories.has(item.category)) return false;
      if (modelProjectedOnly && !item.isModelProjected) return false;
      return true;
    });
  }, [annotatedEvents, selectedCategories, modelProjectedOnly]);

  // Bounded DOM rendering for large logs while allowing progressive expansion
  const visibleSlice =
    filtered.length > visibleLimit ? filtered.slice(filtered.length - visibleLimit) : filtered;
  const hiddenLocalCount = filtered.length - visibleSlice.length;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Top Filter Bar */}
      <div
        className="shrink-0 space-y-2 p-3"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="flex flex-wrap gap-1.5">
          {CATEGORY_FILTERS.map((cat) => {
            const active = selectedCategories.has(cat.id);
            return (
              <button
                key={cat.id}
                type="button"
                onClick={() => toggleCategory(cat.id)}
                className="rounded-full px-2 py-0.5 text-[11px] font-medium transition-colors"
                style={{
                  backgroundColor: active ? 'var(--bg-tonal-4)' : 'var(--bg-tonal-0)',
                  border: `1px solid ${active ? 'var(--border-strong)' : 'var(--border-subtle)'}`,
                  color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                }}
              >
                {cat.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center justify-between gap-2 text-[11.5px]">
          <label className="flex cursor-pointer items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
            <input
              type="checkbox"
              checked={modelProjectedOnly}
              onChange={(e) => setModelProjectedOnly(e.target.checked)}
              className="h-3.5 w-3.5 accent-[var(--accent-cobalt-solid)]"
            />
            <span>仅看参与模型投影事件</span>
          </label>
          <span className="tabular-nums font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
            {filtered.length} / {Math.max(eventsTotalCount, annotatedEvents.length)}
          </span>
        </div>
      </div>

      {/* Timeline List */}
      <div className="rev-scroll flex-1 overflow-y-auto px-2 py-2">
        {(eventsHasMore || hiddenLocalCount > 0) && (
          <div className="mb-2 flex justify-center">
            <button
              type="button"
              disabled={loadingOlderEvents}
              onClick={() => {
                if (hiddenLocalCount > 0) {
                  setVisibleLimit((n) => n + 120);
                } else {
                  onLoadOlderEvents();
                }
              }}
              className="rounded-full px-3 py-1 text-[11px] transition-colors hover:bg-[var(--bg-tonal-4)]"
              style={{
                backgroundColor: 'var(--bg-tonal-3)',
                border: '1px solid var(--border-card)',
                color: 'var(--fg-secondary)',
              }}
            >
              {loadingOlderEvents
                ? '加载中…'
                : hiddenLocalCount > 0
                  ? `显示更早的 ${hiddenLocalCount} 条事件`
                  : '加载更早数据库分页 (before_seq)'}
            </button>
          </div>
        )}

        {visibleSlice.length === 0 ? (
          <div className="py-12 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
            当前筛选条件下无事件记录
          </div>
        ) : (
          <div className="space-y-1">
            {visibleSlice.map((item) => {
              const { event, isRolledBack, rolledBackBySeq, relativeTimeMs } = item;
              const expanded = expandedSeqs.has(event.seq);
              const badge = getEventBadgeStyle(event.type);
              const canFork = event.type === EVENT_TYPES.ASSISTANT_MESSAGE && !isRolledBack;

              return (
                <div
                  key={event.seq}
                  className="overflow-hidden rounded-[7px] transition-colors"
                  style={{
                    backgroundColor: expanded ? 'var(--bg-tonal-3)' : 'transparent',
                    border: expanded
                      ? '1px solid var(--border-card)'
                      : '1px solid transparent',
                    opacity: isRolledBack ? 0.45 : 1,
                  }}
                >
                  <div className="flex min-h-[32px] items-center gap-1.5 px-2 py-1 hover:bg-[var(--hover-wash)]">
                    <button
                      type="button"
                      onClick={() => toggleExpand(event.seq)}
                      className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                    >
                      <span style={{ color: 'var(--fg-muted)' }}>
                        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      </span>

                      <span
                        className={`tabular-nums shrink-0 font-mono text-[11px] ${
                          isRolledBack ? 'line-through' : ''
                        }`}
                        style={{ color: 'var(--fg-muted)' }}
                      >
                        {formatSeq(event.seq)}
                      </span>

                      <span
                        className={`shrink-0 rounded-[4px] px-1.5 py-0.5 font-mono text-[10.5px] font-medium leading-none ${
                          isRolledBack ? 'line-through' : ''
                        }`}
                        style={{
                          backgroundColor: badge.bg,
                          color: badge.color,
                        }}
                      >
                        {event.type}
                      </span>

                      {isRolledBack && rolledBackBySeq !== null && (
                        <span
                          className="tabular-nums truncate font-mono text-[10px]"
                          style={{ color: 'var(--accent-coral-solid)' }}
                        >
                          Rolled Back by #{rolledBackBySeq}
                        </span>
                      )}

                      <span
                        className="tabular-nums ml-auto shrink-0 font-mono text-[10.5px]"
                        style={{ color: 'var(--fg-placeholder)' }}
                      >
                        {formatRelMs(relativeTimeMs)}
                      </span>
                    </button>

                    {canFork && (
                      <button
                        type="button"
                        onClick={() => onForkAtSeq(event.seq)}
                        title={`从 #${event.seq} 派生新分支`}
                        className="ml-1 inline-flex shrink-0 items-center gap-0.5 rounded-[4px] px-1.5 py-0.5 font-mono text-[10.5px] transition-colors hover:bg-[var(--bg-tonal-4)]"
                        style={{
                          border: '1px solid var(--border-card)',
                          color: 'var(--accent-cobalt-solid)',
                        }}
                      >
                        <GitBranch size={10} />
                        <span>Fork</span>
                      </button>
                    )}
                  </div>

                  {expanded && (
                    <div
                      className="px-2.5 pb-2.5 pt-1"
                      style={{ borderTop: '1px solid var(--border-subtle)' }}
                    >
                      <pre
                        className="rev-scroll font-mono-code max-h-[240px] overflow-auto whitespace-pre-wrap break-words rounded-[6px] p-2.5"
                        style={{
                          backgroundColor: 'var(--bg-tonal-0)',
                          border: '1px solid var(--border-subtle)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        {JSON.stringify(event.data, null, 2)}
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
