import { AlertOctagon, CheckCircle2, Target } from 'lucide-react';
import type { GoalProgressSnapshot } from '@/types/events';

interface GoalBannerProps {
  progress: GoalProgressSnapshot;
  isRunning: boolean;
  turnSummary?: boolean;
}

/**
 * Sticky Goal Mode autonomous circuit-breaker banner (§4.3 #6).
 * Height 36px with tabular step, cost, and error counts.
 */
export function GoalBanner({ progress, isRunning, turnSummary = false }: GoalBannerProps) {
  const tripped = Boolean(progress.tripped_breaker);
  const completed = progress.completed;

  const statusColor = tripped
    ? 'var(--fg-coral)'
    : completed
      ? 'var(--fg-emerald)'
      : 'var(--fg-amber)';

  const statusBg = tripped
    ? 'var(--accent-coral-soft)'
    : completed
      ? 'var(--accent-emerald-soft)'
      : 'var(--accent-amber-soft)';

  const statusBorder = tripped
    ? 'var(--accent-coral-border)'
    : completed
      ? 'var(--accent-emerald-border)'
      : 'var(--accent-amber-border)';

  return (
    <div
      data-testid={turnSummary ? 'turn-goal-metrics' : 'goal-monitor-banner'}
      className={turnSummary
        ? 'flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] px-3 py-2 text-xs'
        : 'sticky top-0 z-20 flex min-h-9 shrink-0 items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 text-xs'}
    >
      <div className={turnSummary ? "flex flex-wrap items-center gap-x-3 gap-y-1" : "flex items-center gap-3 overflow-x-auto"}>
        {!turnSummary && <span className="flex shrink-0 items-center gap-1.5 font-medium" style={{ color: statusColor }}>
          {tripped ? (
            <AlertOctagon size={13} />
          ) : completed ? (
            <CheckCircle2 size={13} />
          ) : (
            <Target size={13} />
          )}
          <span>Goal 自治监控</span>
        </span>}

        <span className="tabular-nums shrink-0 font-mono text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
          步数 <strong style={{ color: 'var(--fg-primary)' }}>{progress.steps_used}</strong>
          {progress.max_steps != null ? ` / ${progress.max_steps}` : ''}
        </span>

        <span className="tabular-nums shrink-0 font-mono text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
          费用 <strong style={{ color: 'var(--fg-primary)' }}>${progress.cost_usd.toFixed(2)}</strong>
          {progress.max_cost_usd != null ? ` / $${progress.max_cost_usd.toFixed(2)}` : ''}
        </span>

        <span className="tabular-nums shrink-0 font-mono text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
          连续错误{' '}
          <strong
            style={{
              color:
                progress.consecutive_errors > 0
                  ? 'var(--fg-coral)'
                  : 'var(--fg-primary)',
            }}
          >
            {progress.consecutive_errors}
          </strong>{' '}
          / {progress.max_consecutive_errors}
        </span>
      </div>

      <span
        className="shrink-0 rounded-full px-2 py-0.5 font-mono text-[10.5px] font-medium"
        style={{
          backgroundColor: statusBg,
          border: `1px solid ${statusBorder}`,
          color: statusColor,
        }}
      >
        {tripped
          ? `熔断: ${progress.tripped_breaker}`
          : completed
            ? '已提交结案'
            : isRunning
              ? '自治推进中'
              : turnSummary ? '未提交结案' : '等待确认'}
      </span>
    </div>
  );
}
