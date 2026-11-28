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
import { parseUnifiedDiff } from '@/core/parsers';
import { useUiStore } from '@/stores/uiStore';
import type { ToolCallItem, ToolPermissionBadge } from '@/types/ui';
import { InlineDiffView } from './InlineDiffView';
import { RagRefPill } from './RagRefPill';

const BADGE_STYLE: Record<
  ToolPermissionBadge,
  { bg: string; color: string; border: string }
> = {
  READ: {
    bg: 'var(--bg-tonal-0)',
    color: 'var(--fg-muted)',
    border: 'var(--border-card)',
  },
  WRITE: {
    bg: 'var(--accent-cobalt-soft)',
    color: 'var(--accent-cobalt-solid)',
    border: 'var(--accent-cobalt-border)',
  },
  EXEC: {
    bg: 'var(--accent-amber-soft)',
    color: 'var(--accent-amber-solid)',
    border: 'var(--accent-amber-border)',
  },
  MCP: {
    bg: 'var(--accent-iris-soft)',
    color: 'var(--accent-iris-solid)',
    border: 'var(--accent-iris-border)',
  },
  SUBAGENT: {
    bg: 'var(--accent-iris-soft)',
    color: 'var(--accent-iris-solid)',
    border: 'var(--accent-iris-border)',
  },
};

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
  onOpenFilePreview?: (path: string, startLine?: number, endLine?: number) => void;
}

export function ToolCallCard({
  item,
  onOpenSubagentSession,
  onOpenFilePreview,
}: ToolCallCardProps) {
  const toolCollapseEpoch = useUiStore((s) => s.toolCollapseEpoch);
  const hasDiff = Boolean(item.uiDiff);
  const [expanded, setExpanded] = useState(hasDiff);
  const badge = BADGE_STYLE[item.permissionBadge];
  const durationLabel = formatDurationMs(item.durationMs);

  useEffect(() => {
    if (toolCollapseEpoch > 0) {
      setExpanded(false);
    }
  }, [toolCollapseEpoch]);

  const diffStats = useMemo(
    () => (item.uiDiff ? parseUnifiedDiff(item.uiDiff) : null),
    [item.uiDiff],
  );

  const firstArtifactPath =
    item.artifacts.find((a) => typeof a.path === 'string' && a.path)?.path ?? null;

  return (
    <div
      data-testid="tool-call-card"
      data-tool-name={item.name}
      className="my-1.5 overflow-hidden rounded-[8px] transition-colors"
      style={{
        backgroundColor: 'var(--bg-tonal-3)',
        border: '1px solid var(--border-subtle)',
      }}
    >
      {/* Collapsed Header Row (32px) */}
      <div className="flex h-[32px] w-full items-center gap-2 px-2.5 transition-colors hover:bg-[var(--hover-wash)]">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <span style={{ color: 'var(--fg-muted)' }}>
            {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>

          <span
            className="shrink-0 rounded-[4px] px-1.5 py-0.5 font-mono text-[10px] font-semibold leading-none"
            style={{
              backgroundColor: badge.bg,
              color: badge.color,
              border: `1px solid ${badge.border}`,
            }}
          >
            {item.permissionBadge === 'MCP' && item.name.includes(':')
              ? `MCP:${item.name.split(':')[1] ?? item.name}`
              : item.permissionBadge}
          </span>

          <span
            className="min-w-0 flex-1 truncate font-mono text-[12px]"
            style={{ color: 'var(--fg-primary)' }}
            title={item.summary}
          >
            {item.summary}
          </span>

          {diffStats && (
            <span className="tabular-nums hidden shrink-0 items-center gap-1 font-mono text-[10.5px] sm:inline-flex">
              <span style={{ color: 'var(--accent-emerald-solid)' }}>+{diffStats.added}</span>
              <span style={{ color: 'var(--accent-coral-solid)' }}>-{diffStats.removed}</span>
            </span>
          )}

          {item.permissionBadge === 'SUBAGENT' &&
            (item.subagentSteps !== null || item.subagentTokens !== null) && (
              <span
                className="tabular-nums hidden shrink-0 rounded-full px-1.5 py-0.5 font-mono text-[10px] sm:inline"
                style={{
                  backgroundColor: 'var(--accent-iris-soft)',
                  color: 'var(--accent-iris-solid)',
                }}
              >
                {item.subagentSteps ?? 0}s
                {item.subagentTokens ? ` · ${formatCompactTokens(item.subagentTokens)}` : ''}
              </span>
            )}

          {durationLabel && (
            <span
              className="tabular-nums shrink-0 font-mono text-[11px]"
              style={{ color: 'var(--fg-muted)' }}
            >
              {durationLabel}
            </span>
          )}
        </button>

        {/* Subagent Jump Button */}
        {item.permissionBadge === 'SUBAGENT' && item.childSessionId && onOpenSubagentSession && (
          <button
            type="button"
            onClick={() => onOpenSubagentSession(item.childSessionId!)}
            className="flex shrink-0 items-center gap-1 rounded-[5px] px-2 py-0.5 text-[11px] font-medium transition-colors hover:bg-[var(--bg-tonal-4)]"
            style={{
              backgroundColor: 'var(--accent-iris-soft)',
              border: '1px solid var(--accent-iris-border)',
              color: 'var(--accent-iris-solid)',
            }}
          >
            <Bot size={11} />
            <span>切入子会话 →</span>
          </button>
        )}

        <span className="flex h-4 w-4 shrink-0 items-center justify-center">
          {item.status === 'running' && (
            <Loader2
              size={13}
              className="animate-rev-spin"
              style={{ color: 'var(--mode-accent)' }}
            />
          )}
          {item.status === 'success' && (
            <Check size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
          )}
          {item.status === 'error' && (
            <X size={13} style={{ color: 'var(--accent-coral-solid)' }} />
          )}
          {item.status === 'awaiting_approval' && (
            <Clock size={13} style={{ color: 'var(--accent-amber-solid)' }} />
          )}
        </span>
      </div>

      {/* Expanded Details */}
      {expanded && (
        <div
          className="space-y-2.5 px-3 py-2.5"
          style={{ borderTop: '1px solid var(--border-subtle)' }}
        >
          {/* In-place Unified Diff for write / edit */}
          {item.uiDiff && <InlineDiffView uiDiff={item.uiDiff} />}

          {/* Arguments JSON (collapsed cleanly for diff tools unless needed) */}
          {!item.uiDiff && (
            <div>
              <div className="mb-1 text-[11px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                调用参数 · {item.name}
              </div>
              <pre
                className="rev-scroll font-mono-code max-h-[180px] overflow-auto rounded-[6px] p-2.5"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                  color: 'var(--fg-secondary)',
                }}
              >
                {prettyJson(item.argumentsRaw)}
              </pre>
            </div>
          )}

          {/* Grounded Citations emitted by kb_search */}
          {item.citations.length > 0 && onOpenFilePreview && (
            <div>
              <div className="mb-1.5 text-[11px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                检索命中引用（{item.citations.length}）
              </div>
              <div className="flex flex-wrap gap-1.5">
                {item.citations.map((cit) => (
                  <RagRefPill
                    key={cit.chunk_id}
                    chunkId={cit.chunk_id}
                    docName={cit.doc_name}
                    pageLabel={cit.page_no !== null ? `P.${cit.page_no}` : 'P.?'}
                    citation={cit}
                    onJumpToCitation={onOpenFilePreview}
                  />
                ))}
              </div>
            </div>
          )}

          {/* Output Preview */}
          {item.resultContent !== null && (
            <div>
              <div className="mb-1 flex items-center justify-between text-[11px] font-medium">
                <span
                  style={{
                    color: item.isError ? 'var(--accent-coral-solid)' : 'var(--fg-muted)',
                  }}
                >
                  {item.isError ? '工具返回错误' : '返回结果'}
                </span>
                <span className="tabular-nums font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                  {item.resultContent.length} chars
                </span>
              </div>
              <pre
                className="rev-scroll font-mono-code max-h-[320px] overflow-auto whitespace-pre-wrap break-words rounded-[6px] p-2.5"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: `1px solid ${item.isError ? 'var(--accent-coral-border)' : 'var(--border-subtle)'}`,
                  color: item.isError ? 'var(--accent-coral-solid)' : 'var(--fg-secondary)',
                }}
              >
                {item.resultContent || '(empty output)'}
              </pre>
            </div>
          )}

          {/* L3 Externalized Artifact Jump Banner */}
          {firstArtifactPath && onOpenFilePreview && (
            <button
              type="button"
              onClick={() => onOpenFilePreview(firstArtifactPath)}
              className="flex w-full items-center justify-between rounded-[6px] px-2.5 py-1.5 text-[11.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
              style={{
                backgroundColor: 'var(--accent-cobalt-soft)',
                border: '1px solid var(--accent-cobalt-border)',
                color: 'var(--accent-cobalt-solid)',
              }}
            >
              <span className="flex items-center gap-1.5 truncate font-mono">
                <FileCode2 size={12} />
                <span className="truncate">
                  输出已外置保存至 {firstArtifactPath} · 在右侧检视完整文件
                </span>
              </span>
              <ArrowRight size={12} className="shrink-0" />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
