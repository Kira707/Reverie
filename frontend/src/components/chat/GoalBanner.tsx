import { AlertOctagon, CheckCircle2, Target } from 'lucide-react';
import type { GoalProgressSnapshot } from '@/types/events';

interface GoalBannerProps {
  progress: GoalProgressSnapshot;
  isRunning: boolean;
}

/**
 * Sticky Goal Mode autonomous circuit-breaker banner (§4.3 #6).
 * Height 36px, --surface-glass + blur(12px), tabular-nums steps/cost/consecutive_errors.
 */
export function GoalBanner({ progress, isRunning }: GoalBannerProps) {
  const tripped = Boolean(progress.tripped_breaker);
  const completed = progress.completed;

  const statusColor = tripped
    ? 'var(--accent-coral-solid)'
    : completed
      ? 'var(--accent-emerald-solid)'
      : 'var(--accent-amber-solid)';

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
      data-testid="goal-monitor-banner"
      className="sticky top-0 z-20 flex h-[36px] shrink-0 items-center justify-between gap-3 px-4 text-[12px]"
      style={{
        backgroundColor: 'var(--surface-glass)',
        backdropFilter: 'blur(12px)',
        borderBottom: '1px solid var(--border-subtle)',
      }}
    >
      <div className="flex items-center gap-3 overflow-x-auto">
        <span className="flex shrink-0 items-center gap-1.5 font-medium" style={{ color: statusColor }}>
          {tripped ? (
            <AlertOctagon size={13} />
          ) : completed ? (
            <CheckCircle2 size={13} />
          ) : (
            <Target size={13} />
          )}
          <span>Goal 自治监控</span>
        </span>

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
                  ? 'var(--accent-coral-solid)'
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
            ? '目标已达标'
            : isRunning
              ? '自治推进中'
              : '待命'}
      </span>
    </div>
  );
}
