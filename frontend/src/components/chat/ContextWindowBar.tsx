import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Layers } from 'lucide-react';
import { formatCompactTokens, formatCostUsd } from '@/core/eventProjector';
import type { ContextWaterline } from '@/types/ui';

interface ContextWindowBarProps {
  waterline: ContextWaterline;
  fallbackEstimatedTokens?: number;
  fallbackCachedPrefixTokens?: number;
  fallbackContextWindow?: number;
  onOpenPromptBlocks: () => void;
}

/**
 * Flush top-edge dual-layer horizontal context window bar embedded in the Composer.
 * Segment 1: Prefix Cache hit (deep cobalt); Segment 2: Active uncached delta (bright cobalt -> amber -> coral).
 * Includes fixed 80% passive compaction threshold tick and click-to-inspect detail popover.
 */
export function ContextWindowBar({
  waterline,
  fallbackEstimatedTokens = 0,
  fallbackCachedPrefixTokens = 0,
  fallbackContextWindow = 128_000,
  onOpenPromptBlocks,
}: ContextWindowBarProps) {
  const [popoverOpen, setPopoverOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!popoverOpen) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setPopoverOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [popoverOpen]);

  const contextWindow =
    waterline.contextWindow > 0 ? waterline.contextWindow : fallbackContextWindow;

  const usingFallback = !waterline.hasUsage && fallbackEstimatedTokens > 0;
  const promptTokens = usingFallback ? fallbackEstimatedTokens : waterline.promptTokens;
  const cachedTokens = usingFallback
    ? Math.min(fallbackCachedPrefixTokens, fallbackEstimatedTokens)
    : waterline.cachedTokens;
  const isEstimated = waterline.isEstimated || usingFallback;

  const totalRatio = contextWindow > 0 ? Math.min(1, promptTokens / contextWindow) : 0;
  const cachedRatio = contextWindow > 0 ? Math.min(totalRatio, cachedTokens / contextWindow) : 0;
  const deltaRatio = Math.max(0, totalRatio - cachedRatio);

  const pct = Math.round(totalRatio * 100);
  const cacheHitPct = promptTokens > 0 ? Math.round((cachedTokens / promptTokens) * 100) : 0;

  const deltaColor =
    totalRatio > 0.85
      ? 'var(--waterline-danger)'
      : totalRatio >= 0.7
        ? 'var(--waterline-warn)'
        : 'var(--waterline-active)';

  const prefixTilde = isEstimated ? '~' : '';

  return (
    <div
      ref={rootRef}
      className="relative flex h-[26px] items-center gap-3 px-[14px] select-none"
      style={{ borderBottom: '1px solid var(--border-subtle)' }}
    >
      <button
        type="button"
        onClick={() => setPopoverOpen((v) => !v)}
        className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
        title="点击查看上下文 Token 拆分与本会话累计计费"
      >
        <span
          className="shrink-0 font-mono text-[11px] font-medium"
          style={{ color: 'var(--fg-muted)' }}
        >
          Context
        </span>

        {/* 5px Dual-Layer Progress Track */}
        <div
          className="relative h-[5px] min-w-[140px] flex-1 rounded-full"
          style={{ backgroundColor: 'var(--bg-tonal-0)' }}
        >
          <div className="flex h-full w-full overflow-hidden rounded-full">
            {/* Layer 1: Prefix Cache Hit */}
            <div
              className="h-full transition-[width]"
              style={{
                width: `${cachedRatio * 100}%`,
                backgroundColor: 'var(--waterline-cached)',
                transitionDuration: 'var(--dur-normal)',
              }}
            />
            {/* Layer 2: Active Uncached Delta */}
            <div
              className="h-full transition-[width,background-color]"
              style={{
                width: `${deltaRatio * 100}%`,
                backgroundColor: deltaColor,
                transitionDuration: 'var(--dur-normal)',
              }}
            />
          </div>

          {/* 80% Passive Compaction Threshold Tick */}
          <span
            title="80% 被动压缩触发线"
            className="pointer-events-auto absolute top-1/2 -translate-y-1/2"
            style={{
              left: '80%',
              height: '9px',
              width: '1.5px',
              backgroundColor: 'var(--fg-muted)',
              borderRadius: '1px',
            }}
          />
        </div>

        {/* Monospace Tabular Readout */}
        <span
          className="tabular-nums shrink-0 font-mono text-[11.5px] leading-[1.35]"
          style={{
            color:
              totalRatio > 0.85
                ? 'var(--accent-coral-solid)'
                : totalRatio >= 0.7
                  ? 'var(--accent-amber-solid)'
                  : 'var(--fg-muted)',
          }}
        >
          {prefixTilde}
          {formatCompactTokens(promptTokens)} / {formatCompactTokens(contextWindow)} ({pct}%)
        </span>
      </button>

      {/* Upward Detail Popover (280px) */}
      {popoverOpen && (
        <div
          className="optical-popover absolute bottom-[32px] right-3 z-40 w-[280px] rounded-[12px] p-3.5"
        >
          <div className="mb-2.5 flex items-center justify-between">
            <span className="text-[12px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
              上下文水位与计费明细
            </span>
            <span className="font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
              {waterline.model || '估算基线'}
            </span>
          </div>

          <div className="space-y-1.5 text-[12px]">
            <div className="flex items-center justify-between">
              <span style={{ color: 'var(--fg-muted)' }}>Prompt Tokens</span>
              <span className="tabular-nums font-mono" style={{ color: 'var(--fg-primary)' }}>
                {prefixTilde}
                {promptTokens.toLocaleString()}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5" style={{ color: 'var(--fg-muted)' }}>
                <span
                  className="inline-block h-2 w-2 rounded-full"
                  style={{ backgroundColor: 'var(--waterline-cached)' }}
                />
                Cached Prefix
              </span>
              <span className="tabular-nums font-mono" style={{ color: 'var(--accent-cobalt-solid)' }}>
                {cachedTokens.toLocaleString()} ({cacheHitPct}%)
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span style={{ color: 'var(--fg-muted)' }}>Completion Tokens</span>
              <span className="tabular-nums font-mono" style={{ color: 'var(--fg-primary)' }}>
                {waterline.completionTokens.toLocaleString()}
              </span>
            </div>
            <div
              className="mt-1 flex items-center justify-between pt-1.5"
              style={{ borderTop: '1px solid var(--border-subtle)' }}
            >
              <span style={{ color: 'var(--fg-muted)' }}>本会话累计费用</span>
              <span className="tabular-nums font-mono font-medium" style={{ color: 'var(--accent-emerald-solid)' }}>
                {formatCostUsd(waterline.cumulativeCostUsd)}
              </span>
            </div>
          </div>

          <div
            className="mt-3 pt-2.5"
            style={{ borderTop: '1px solid var(--border-subtle)' }}
          >
            <button
              type="button"
              onClick={() => {
                setPopoverOpen(false);
                onOpenPromptBlocks();
              }}
              className="flex w-full items-center justify-between rounded-[6px] px-2.5 py-1.5 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
              style={{
                backgroundColor: 'var(--accent-cobalt-soft)',
                border: '1px solid var(--accent-cobalt-border)',
                color: 'var(--accent-cobalt-solid)',
              }}
            >
              <span className="flex items-center gap-1.5">
                <Layers size={13} />
                <span>查看 Prompt 结构积木</span>
              </span>
              <ArrowRight size={13} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
