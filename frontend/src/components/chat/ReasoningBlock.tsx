import { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { formatDurationMs } from '@/core/eventProjector';

interface ReasoningBlockProps {
  reasoning: string;
  isStreaming: boolean;
  hasContentStarted: boolean;
  durationMs: number | null;
}

/**
 * Editorial margin-note CoT block: 2px iris vertical bar, auto-expanded during
 * reasoning stream, smoothly collapses when final text arrives unless user pinned it open.
 */
export function ReasoningBlock({
  reasoning,
  isStreaming,
  hasContentStarted,
  durationMs,
}: ReasoningBlockProps) {
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null);

  useEffect(() => {
    if (isStreaming && userExpanded === null) {
      return;
    }
  }, [isStreaming, userExpanded]);

  if (!reasoning.trim()) return null;

  const isOpen =
    userExpanded !== null ? userExpanded : isStreaming || !hasContentStarted;

  const durationLabel = formatDurationMs(durationMs);

  return (
    <div
      className="my-2 pl-3"
      style={{ borderLeft: '2px solid rgba(165, 138, 248, 0.42)' }}
    >
      <button
        type="button"
        onClick={() => setUserExpanded(!isOpen)}
        className="flex items-center gap-1.5 py-0.5 text-[12px] font-medium transition-colors hover:text-[var(--fg-primary)]"
        style={{ color: 'var(--fg-muted)' }}
      >
        {isStreaming ? (
          <span
            className="animate-rev-pulse h-1.5 w-1.5 rounded-full"
            style={{ backgroundColor: 'var(--accent-iris-solid)' }}
          />
        ) : isOpen ? (
          <ChevronDown size={13} />
        ) : (
          <ChevronRight size={13} />
        )}
        <span>{isStreaming ? '正在思考…' : '思考过程'}</span>
        {durationLabel && (
          <span className="tabular-nums font-mono text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
            · {durationLabel}
          </span>
        )}
      </button>

      {isOpen && (
        <div
          className="mt-1.5 whitespace-pre-wrap break-words text-[13px] leading-[1.6]"
          style={{ color: 'var(--fg-secondary)' }}
        >
          {reasoning}
        </div>
      )}
    </div>
  );
}
