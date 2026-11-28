import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Layers, Loader2, Scissors } from 'lucide-react';
import { formatCompactTokens, formatCostUsd } from '@/core/eventProjector';
import type { ContextWaterline } from '@/types/ui';

interface ContextWindowBarProps {
  waterline: ContextWaterline;
  fallbackEstimatedTokens?: number;
  fallbackCachedPrefixTokens?: number;
  fallbackContextWindow?: number;
  isStreaming?: boolean;
  compacting?: boolean;
  onOpenPromptBlocks: () => void;
  onCompactSession: (keepHint: string) => Promise<void>;
}

/**
 * Flush top-edge dual-layer horizontal context window bar embedded in the Composer.
 * Segment 1: Prefix Cache hit (deep cobalt); Segment 2: Active uncached delta (bright cobalt -> amber -> coral).
 * Includes fixed 80% passive compaction threshold tick, detail popover, and manual keep_hint /compact trigger.
 */
export function ContextWindowBar({
  waterline,
  fallbackEstimatedTokens = 0,
  fallbackCachedPrefixTokens = 0,
  fallbackContextWindow = 128_000,
  isStreaming = false,
  compacting = false,
  onOpenPromptBlocks,
  onCompactSession,
}: ContextWindowBarProps) {
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [showCompactForm, setShowCompactForm] = useState(false);
  const [keepHint, setKeepHint] = useState('');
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

  const handleRunCompact = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    await onCompactSession(keepHint);
    setKeepHint('');
    setShowCompactForm(false);
    setPopoverOpen(false);
  };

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
        title="点击查看上下文 Token 拆分、累计计费或手动压缩上下文"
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
            <div
              className="h-full transition-[width]"
              style={{
                width: `${cachedRatio * 100}%`,
                backgroundColor: 'var(--waterline-cached)',
                transitionDuration: 'var(--dur-normal)',
              }}
            />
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

      {/* Upward Detail & Manual Compaction Popover (290px) */}
      {popoverOpen && (
        <div className="optical-popover absolute bottom-[32px] right-3 z-40 w-[296px] rounded-[12px] p-3.5">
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
            className="mt-3 space-y-2 pt-2.5"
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

            {!showCompactForm ? (
              <button
                type="button"
                disabled={isStreaming || compacting}
                onClick={() => setShowCompactForm(true)}
                className="flex w-full items-center justify-between rounded-[6px] px-2.5 py-1.5 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-45"
                style={{
                  backgroundColor: 'var(--bg-tonal-3)',
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <span className="flex items-center gap-1.5">
                  <Scissors size={12} style={{ color: 'var(--accent-amber-solid)' }} />
                  <span>手动压缩上下文</span>
                </span>
                <span className="font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
                  /compact
                </span>
              </button>
            ) : (
              <form onSubmit={handleRunCompact} className="space-y-1.5">
                <input
                  type="text"
                  value={keepHint}
                  onChange={(e) => setKeepHint(e.target.value)}
                  placeholder="保留提示（如：保留 SQL 结构与报错堆栈）"
                  className="h-7 w-full rounded-[6px] px-2 text-[11.5px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-primary)',
                  }}
                />
                <div className="flex justify-end gap-1.5">
                  <button
                    type="button"
                    onClick={() => setShowCompactForm(false)}
                    className="h-6 rounded-[5px] px-2 text-[11px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={isStreaming || compacting}
                    className="flex h-6 items-center gap-1 rounded-[5px] px-2.5 text-[11px] font-medium text-black disabled:opacity-50"
                    style={{ backgroundColor: 'var(--accent-amber-solid)' }}
                  >
                    {compacting && <Loader2 size={10} className="animate-rev-spin" />}
                    <span>{compacting ? '压缩中…' : '确认压缩'}</span>
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
