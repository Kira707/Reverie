import { useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Loader2,
  X,
} from 'lucide-react';
import { formatDurationMs } from '@/core/eventProjector';
import type { ToolCallItem, ToolPermissionBadge } from '@/types/ui';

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
}

export function ToolCallCard({ item, onSubmitApproval }: ToolCallCardProps) {
  const [expanded, setExpanded] = useState(item.status === 'awaiting_approval');
  const [rejectReason, setRejectReason] = useState('');
  const badge = BADGE_STYLE[item.permissionBadge];
  const durationLabel = formatDurationMs(item.durationMs);
  const isApproval = item.status === 'awaiting_approval';

  return (
    <div
      className="my-1.5 overflow-hidden rounded-[8px] transition-colors"
      style={{
        backgroundColor: 'var(--bg-tonal-3)',
        border: isApproval
          ? '1px solid rgba(242, 184, 75, 0.45)'
          : '1px solid var(--border-subtle)',
        backgroundImage: isApproval
          ? 'radial-gradient(80% 48px at 50% 0%, rgba(242, 184, 75, 0.10), transparent)'
          : undefined,
      }}
    >
      {/* Collapsed Header Row (32px) */}
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex h-[32px] w-full items-center gap-2 px-2.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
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
          {item.permissionBadge}
        </span>

        <span
          className="min-w-0 flex-1 truncate font-mono text-[12px]"
          style={{ color: 'var(--fg-primary)' }}
          title={item.summary}
        >
          {item.summary}
        </span>

        {durationLabel && (
          <span
            className="tabular-nums shrink-0 font-mono text-[11px]"
            style={{ color: 'var(--fg-muted)' }}
          >
            {durationLabel}
          </span>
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
      </button>

      {/* Expanded Details */}
      {expanded && (
        <div
          className="space-y-2 px-3 py-2.5"
          style={{ borderTop: '1px solid var(--border-subtle)' }}
        >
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

          {isApproval && onSubmitApproval && (
            <div
              className="space-y-2 rounded-[8px] p-2.5"
              style={{
                backgroundColor: 'var(--accent-amber-soft)',
                border: '1px solid var(--accent-amber-border)',
              }}
            >
              <div
                className="flex items-center gap-1.5 text-[12px] font-medium"
                style={{ color: 'var(--accent-amber-solid)' }}
              >
                <AlertTriangle size={13} />
                <span>等待人工批准执行</span>
                {item.approvalReason && (
                  <span className="font-normal" style={{ color: 'var(--fg-secondary)' }}>
                    — {item.approvalReason}
                  </span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={rejectReason}
                  onChange={(e) => setRejectReason(e.target.value)}
                  placeholder="可选：拒绝说明或修改建议…"
                  className="h-7 min-w-[180px] flex-1 rounded-[6px] px-2 text-[12px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                  }}
                />
                <button
                  type="button"
                  onClick={() => onSubmitApproval(item.id, false, rejectReason)}
                  className="h-7 rounded-[6px] px-2.5 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
                  style={{
                    border: '1px solid var(--border-strong)',
                    color: 'var(--fg-secondary)',
                  }}
                >
                  拒绝
                </button>
                <button
                  type="button"
                  onClick={() => onSubmitApproval(item.id, true)}
                  className="h-7 rounded-[6px] px-3 text-[12px] font-medium text-black"
                  style={{ backgroundColor: 'var(--accent-amber-solid)' }}
                >
                  批准继续执行
                </button>
              </div>
            </div>
          )}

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
        </div>
      )}
    </div>
  );
}
