import { useEffect, useMemo, useState } from 'react';
import {
  ArrowRight,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  FileCode2,
  Loader2,
  X,
} from 'lucide-react';
import { formatCompactTokens, formatDurationMs } from '@/core/eventProjector';
import { SourceBadge } from '@/components/common/SourceBadge';
import { parseUnifiedDiff } from '@/core/parsers';
import { useUiStore } from '@/stores/uiStore';
import type { ToolCallItem } from '@/types/ui';
import { InlineDiffView } from './InlineDiffView';
import { RagRefPill } from './RagRefPill';

function prettyJson(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

interface ToolCallCardProps {
  item: ToolCallItem;
  onSubmitApproval?: (callId: string, approved: boolean, reason?: string) => void;
  onOpenSubagentSession?: (childSessionId: string) => void;
  onOpenFilePreview?: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}

/**
 * Airy borderless lightweight collapsible tool step row keeping canvas clean & spacious.
 */
export function ToolCallCard({
  item,
  onOpenSubagentSession,
  onOpenFilePreview,
}: ToolCallCardProps) {
  const toolCollapseEpoch = useUiStore((s) => s.toolCollapseEpoch);
  const hasDiff = Boolean(item.uiDiff);
  const [expanded, setExpanded] = useState(hasDiff);
  const durationLabel = formatDurationMs(item.durationMs);
  const approvalWaitLabel = formatDurationMs(item.approvalWaitMs ?? null);

  useEffect(() => {
    if (toolCollapseEpoch > 0) {
      setExpanded(false);
    }
  }, [toolCollapseEpoch]);

  const diff = item.uiDiff ?? (item.status === 'running' ? item.previewDiff : undefined);
  const diffStats = useMemo(() => (diff ? parseUnifiedDiff(diff) : null), [diff]);

  const firstArtifactPath =
    item.artifacts.find((a) => typeof a.path === 'string' && a.path)?.path ?? null;
  const role = item.subagentRole === 'explore' ? '探索 · explore'
    : item.subagentRole === 'review' ? '审查 · review' : item.subagentAgent;
  const subagentPhase = item.subagentStatus === 'completed' ? '已完成'
    : item.subagentStatus === 'timed_out' ? '已超时'
    : item.subagentStatus === 'interrupted' ? '已停止'
    : item.subagentStatus === 'budget_exhausted' ? '步数用尽'
    : item.subagentStatus === 'truncated' ? '输出截断'
    : item.subagentStatus || item.status === 'error' ? '未完成' : '进行中';

  return (
    <div
      data-testid="tool-call-card"
      data-tool-name={item.name}
      className="my-1 overflow-hidden rounded-[10px] transition-colors"
      style={{
        backgroundColor: expanded ? 'var(--bg-subtle)' : 'transparent',
      }}
    >
      {/* Lightweight Collapsible Row */}
      <div className="flex min-h-[30px] w-full items-center gap-2 rounded-[10px] px-2 py-1 transition-colors hover:bg-[var(--hover-wash)]">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          title={item.summary || undefined}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <span style={{ color: 'var(--fg-muted)' }}>
            {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>

          <span
            className="max-w-[40%] shrink-0 truncate font-mono text-[12px] font-medium"
            style={{ color: 'var(--fg-secondary)' }}
          >
            {item.name}
          </span>

          <span
            className="min-w-0 flex-1 truncate text-[12px]"
            style={{ color: 'var(--fg-muted)' }}
          >
            {item.summary}
          </span>

          {item.source && <SourceBadge source={item.source} />}

          {diffStats && (diffStats.added > 0 || diffStats.removed > 0) && (
            <span
              className="tabular-nums flex shrink-0 items-center gap-1 font-mono text-[11px]"
              title={item.uiDiff ? '实际变更行数' : '预计变更行数'}
            >
              <span style={{ color: 'var(--fg-emerald)' }}>+{diffStats.added}</span>
              <span style={{ color: 'var(--fg-coral)' }}>-{diffStats.removed}</span>
            </span>
          )}

          {item.citations.length > 0 && (
            <span
              className="tabular-nums shrink-0 rounded-full px-2 py-0.5 text-[10.5px]"
              style={{
                backgroundColor: 'var(--accent-cobalt-soft)',
                color: 'var(--fg-cobalt)',
              }}
            >
              {item.citations.length} 处参考
            </span>
          )}

          {durationLabel && (
            <span
              className="tabular-nums shrink-0 text-[11.5px]"
              style={{ color: 'var(--fg-muted)' }}
            >
              执行 {durationLabel}
            </span>
          )}

          <span className="shrink-0">
            {item.status === 'running' && (
              <Loader2
                size={13}
                className="animate-rev-spin"
                style={{ color: 'var(--accent-cobalt-solid)' }}
              />
            )}
            {item.status === 'awaiting_approval' && (
              <Clock size={13} style={{ color: 'var(--accent-amber-solid)' }} />
            )}
            {item.status === 'success' && (
              <Check size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
            )}
            {item.status === 'error' && (
              <X size={13} style={{ color: 'var(--accent-coral-solid)' }} />
            )}
          </span>
        </button>

        {item.childSessionId && onOpenSubagentSession && (
          <button
            type="button"
            onClick={() => onOpenSubagentSession(item.childSessionId!)}
            className="inline-flex h-6 shrink-0 items-center gap-1 rounded-[7px] px-2 text-[11px] font-medium transition-colors hover:bg-[var(--hover-wash-strong)]"
            style={{
              backgroundColor: 'var(--accent-iris-soft)',
              color: 'var(--accent-iris-solid)',
            }}
          >
            <Bot size={11} />
            <span>子任务</span>
            <ArrowRight size={10} />
          </button>
        )}

        {firstArtifactPath && onOpenFilePreview && (
          <button
            type="button"
            onClick={() => onOpenFilePreview(firstArtifactPath)}
            className="inline-flex h-6 shrink-0 items-center gap-1 rounded-[7px] px-2 text-[11px] font-medium transition-colors hover:bg-[var(--hover-wash-strong)]"
            style={{ color: 'var(--accent-cobalt-solid)' }}
          >
            <FileCode2 size={11} />
            <span>查看文件</span>
          </button>
        )}
      </div>

      {role && (
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3.5 pb-1.5 text-[11.5px] text-[var(--fg-secondary)]">
          <span className="rounded-full bg-[var(--accent-iris-soft)] px-2 py-0.5 font-medium text-[var(--fg-iris)]">{role}</span>
          <span>{subagentPhase}</span>
          {item.subagentSteps !== null && (
            <span className="tabular-nums">{item.subagentSteps}{item.subagentMaxSteps ? `/${item.subagentMaxSteps}` : ''} 步</span>
          )}
          {item.subagentTokens !== null && <span className="tabular-nums">{formatCompactTokens(item.subagentTokens)} tokens</span>}
        </div>
      )}
      {item.subagentSummary?.findings && (
        <p className={`whitespace-pre-wrap break-words px-3.5 pb-2 text-[12px] text-[var(--fg-secondary)] ${expanded ? '' : 'line-clamp-2'}`}>
          <span className="font-medium">{item.subagentSummary.complete ? '摘要' : '阶段发现'} · </span>
          {item.subagentSummary.findings}
        </p>
      )}

      {/* Expanded Details */}
      {expanded && (
        <div className="space-y-2.5 px-3.5 pb-3 pt-1 text-[12px]">
          {approvalWaitLabel && (
            <div className="tabular-nums" style={{ color: 'var(--fg-muted)' }}>
              等待审批 {approvalWaitLabel}
            </div>
          )}
          {item.uiDiff && <InlineDiffView uiDiff={item.uiDiff} />}

          {Boolean(item.subagentSummary?.references?.length) && (
            <ul aria-label="子任务证据" className="space-y-0.5">
              {item.subagentSummary?.references?.map((ref) => (
                <li key={ref.path} className="break-all text-[var(--fg-secondary)]">
                  {onOpenFilePreview ? (
                    <button type="button" className="min-h-6 text-left text-[var(--fg-cobalt)] hover:underline"
                      onClick={() => onOpenFilePreview(ref.path, ref.start_line ?? undefined, ref.end_line ?? undefined)}>
                      {ref.path}{ref.start_line ? `:${ref.start_line}` : ''}
                    </button>
                  ) : <span>{ref.path}{ref.start_line ? `:${ref.start_line}` : ''}</span>}
                </li>
              ))}
            </ul>
          )}

          {item.citations.length > 0 && (
            <div>
              <div className="mb-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                检索参考（点击定位原文）
              </div>
              <div className="flex flex-wrap gap-1.5">
                {item.citations.map((c) => (
                  <RagRefPill
                    key={c.chunk_id}
                    chunkId={c.chunk_id}
                    docName={c.doc_name}
                    pageLabel={c.page_no !== null ? `P.${c.page_no}` : '节'}
                    citation={c}
                    onJumpToCitation={(path, s, e, page) => onOpenFilePreview?.(path, s, e, page)}
                  />
                ))}
              </div>
            </div>
          )}

          <div>
            <div className="mb-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
              调用参数
            </div>
            <pre
              className="rev-scroll font-mono-code max-h-[160px] overflow-auto rounded-[8px] p-2.5 text-[11.5px]"
              style={{
                backgroundColor: 'var(--bg-surface)',
                color: 'var(--fg-secondary)',
              }}
            >
              {prettyJson(item.argumentsRaw)}
            </pre>
          </div>

          {item.resultContent !== null && (
            <div>
              <div className="mb-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                {item.isError ? '执行错误' : '返回结果'}
              </div>
              <pre
                className="rev-scroll font-mono-code max-h-[220px] overflow-auto rounded-[8px] p-2.5 text-[11.5px] whitespace-pre-wrap break-words"
                style={{
                  backgroundColor: item.isError
                    ? 'var(--accent-coral-soft)'
                    : 'var(--bg-surface)',
                  color: item.isError ? 'var(--accent-coral-solid)' : 'var(--fg-secondary)',
                }}
              >
                {item.resultContent || '(空输出)'}
              </pre>
            </div>
          )}

          {item.artifacts.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {item.artifacts.map((art, i) => {
                const path = typeof art.path === 'string' ? art.path : null;
                const label = path ?? art.name ?? `产物 ${i + 1}`;
                return (
                  <button
                    key={`${label}-${i}`}
                    type="button"
                    disabled={!path || !onOpenFilePreview}
                    onClick={() => path && onOpenFilePreview?.(path)}
                    className="inline-flex items-center gap-1 rounded-[7px] px-2 py-0.5 font-mono text-[11px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor: 'var(--bg-surface)',
                      color: 'var(--accent-cobalt-solid)',
                    }}
                  >
                    <FileCode2 size={11} />
                    <span>{label}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
