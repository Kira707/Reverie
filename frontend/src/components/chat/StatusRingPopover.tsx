import { useEffect, useRef, useState } from 'react';
import { ChevronRight, Loader2, Minimize2 } from 'lucide-react';
import { formatCompactTokens } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ContextWaterline } from '@/types/ui';

interface StatusRingPopoverProps {
  waterline: ContextWaterline;
}

/**
 * Minimal Circular Progress Ring Button (○ X%) + Upward Telemetry Popover (Reference Image 2):
 * - Replaces the old horizontal context progress bar completely.
 * - Shows Context usage, Cache hit rate, Account Quota, optional compact action,
 *   and a subtle link ("查看本次请求明细 ›") to open the on-demand TurnTraceTab.
 */
export function StatusRingPopover({ waterline }: StatusRingPopoverProps) {
  const { quota } = useAuthStore();
  const {
    activeSessionId,
    sessionStatus,
    compacting,
    isStreaming,
    refreshSessionStatus,
    compactSession,
  } = useSessionStore();
  const { openTraceTab } = useUiStore();

  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  const handleToggle = () => {
    const next = !open;
    setOpen(next);
    if (next && activeSessionId) {
      void refreshSessionStatus(activeSessionId);
    }
  };

  const ctx = sessionStatus?.context;
  const usedTokens = ctx ? ctx.used_tokens : waterline.promptTokens;
  const limitTokens =
    sessionStatus?.context_window ?? (ctx ? ctx.limit_tokens : waterline.contextWindow);
  const softCompactTokens = sessionStatus?.auto_compact_soft_tokens ?? null;
  const ratio =
    limitTokens > 0
      ? Math.max(0, Math.min(1, usedTokens / limitTokens))
      : ctx
        ? Math.max(0, Math.min(1, ctx.usage_ratio))
        : Math.max(0, Math.min(1, waterline.usageRatio));
  const pct = Math.round(ratio * 100);
  const cacheHitRate = ctx ? ctx.cache_hit_rate : waterline.cacheHitRate;
  const cachedTokens = ctx ? ctx.cached_tokens : waterline.cachedTokens;
  const activeQuota = sessionStatus?.quota ?? quota;

  // 3-tier semantic color
  const ringColor =
    pct >= 85
      ? 'var(--waterline-danger)'
      : pct >= 65
        ? 'var(--waterline-warn)'
        : pct > 0
          ? 'var(--accent-cobalt-solid)'
          : 'var(--fg-placeholder)';

  const radius = 6;
  const circumference = 2 * Math.PI * radius;
  const strokeDashoffset = circumference * (1 - Math.max(ratio, pct > 0 ? 0.04 : 0));

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        data-testid="status-ring-btn"
        onClick={handleToggle}
        title="上下文与账号状态"
        className="flex h-[32px] items-center gap-1.5 rounded-full px-2.5 text-[12.5px] transition-colors hover:bg-[var(--hover-wash)]"
        style={{ color: 'var(--fg-secondary)' }}
      >
        <svg width="16" height="16" viewBox="0 0 16 16" className="shrink-0 -rotate-90">
          <circle
            cx="8"
            cy="8"
            r={radius}
            fill="none"
            stroke="var(--border-strong)"
            strokeWidth="1.6"
          />
          <circle
            cx="8"
            cy="8"
            r={radius}
            fill="none"
            stroke={ringColor}
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={strokeDashoffset}
          />
        </svg>
        <span className="tabular-nums font-medium" style={{ color: 'var(--fg-secondary)' }}>
          {pct}%
        </span>
      </button>

      {open && (
        <div
          data-testid="status-ring-popover"
          className="optical-popover absolute bottom-10 right-0 z-40 w-[290px] rounded-[16px] p-4 text-[12.5px]"
          style={{ backgroundColor: 'var(--bg-elevated)' }}
        >
          <div className="mb-3 flex items-center justify-between">
            <span className="font-medium" style={{ color: 'var(--fg-primary)' }}>
              会话状态概览
            </span>
            <span className="tabular-nums text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
              {pct}%
            </span>
          </div>

          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <span style={{ color: 'var(--fg-muted)' }}>上下文占用</span>
              <span
                data-testid="status-ring-context-usage"
                className="tabular-nums font-medium"
                style={{ color: 'var(--fg-primary)' }}
              >
                {formatCompactTokens(usedTokens)} / {formatCompactTokens(limitTokens)}
              </span>
            </div>

            {softCompactTokens !== null && softCompactTokens > 0 && (
              <div className="flex items-center justify-between">
                <span style={{ color: 'var(--fg-muted)' }}>自动压缩阈值</span>
                <span className="tabular-nums font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  {formatCompactTokens(softCompactTokens)} tokens
                </span>
              </div>
            )}

            <div className="flex items-center justify-between">
              <span style={{ color: 'var(--fg-muted)' }}>缓存命中率</span>
              <span
                className="tabular-nums font-medium"
                style={{ color: 'var(--fg-cobalt)' }}
              >
                {Math.round(cacheHitRate * 100)}%
                {cachedTokens > 0 ? ` (${formatCompactTokens(cachedTokens)})` : ''}
              </span>
            </div>

            {activeQuota && (
              <div className="flex items-center justify-between">
                <span style={{ color: 'var(--fg-muted)' }}>账号配额</span>
                <span className="tabular-nums font-medium" style={{ color: 'var(--fg-primary)' }}>
                  ${activeQuota.quota_usd_used.toFixed(3)} / ${activeQuota.quota_usd_limit.toFixed(2)}
                </span>
              </div>
            )}
          </div>

          {activeSessionId && (
            <div
              className="mt-3.5 flex items-center justify-between gap-2 pt-3"
              style={{ borderTop: '1px solid var(--border-subtle)' }}
            >
              <button
                type="button"
                disabled={compacting || isStreaming}
                onClick={() => void compactSession()}
                className="inline-flex items-center gap-1 rounded-[8px] px-2 py-1 text-[12px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-45"
                style={{ color: 'var(--fg-secondary)' }}
              >
                {compacting ? (
                  <Loader2 size={12} className="animate-rev-spin" />
                ) : (
                  <Minimize2 size={12} />
                )}
                <span>压缩上下文</span>
              </button>

              <button
                type="button"
                data-testid="open-turn-trace-link"
                onClick={() => {
                  setOpen(false);
                  openTraceTab();
                }}
                className="inline-flex items-center gap-0.5 rounded-[8px] px-2 py-1 text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{ color: 'var(--fg-muted)' }}
              >
                <span>查看本次请求明细</span>
                <ChevronRight size={13} />
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
