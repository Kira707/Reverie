import { useLayoutEffect, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Copy } from 'lucide-react';

export const LONG_CODE_COLLAPSE_THRESHOLD = 48;
const COLLAPSED_PREVIEW_LINES = 12;

interface CollapsibleCodeBlockProps {
  code: string;
  language?: string;
  isStreaming?: boolean;
}

/**
 * Long code block (>= 48 lines when closed) with sticky header bar and
 * scrollTop-compensated manual collapse retaining the first 12 lines (§4.3 #7).
 */
export function CollapsibleCodeBlock({
  code,
  language = 'text',
  isStreaming = false,
}: CollapsibleCodeBlockProps) {
  const [collapsed, setCollapsed] = useState(false);
  const [copied, setCopied] = useState(false);

  const blockRef = useRef<HTMLDivElement>(null);
  const pendingCompensationRef = useRef<{
    scrollContainer: HTMLElement;
    prevHeight: number;
    wasTopAboveViewport: boolean;
  } | null>(null);

  const normalized = code.replace(/\r\n/g, '\n').replace(/\n$/, '');
  const lines = normalized.split('\n');
  const lineCount = lines.length;
  const isLongClosed = !isStreaming && lineCount >= LONG_CODE_COLLAPSE_THRESHOLD;

  const displayCode =
    collapsed && isLongClosed
      ? lines.slice(0, COLLAPSED_PREVIEW_LINES).join('\n')
      : normalized;

  // Compensate scrollTop immediately after collapsing so reading viewport does not jump
  useLayoutEffect(() => {
    const pending = pendingCompensationRef.current;
    if (!pending || !blockRef.current) return;
    pendingCompensationRef.current = null;
    if (!pending.wasTopAboveViewport) return;

    const nextHeight = blockRef.current.offsetHeight;
    const heightDiff = pending.prevHeight - nextHeight;
    if (heightDiff > 0) {
      pending.scrollContainer.scrollTop = Math.max(
        0,
        pending.scrollContainer.scrollTop - heightDiff,
      );
    }
  }, [collapsed]);

  const handleToggleCollapse = () => {
    if (!collapsed && blockRef.current) {
      const scrollContainer = blockRef.current.closest<HTMLElement>('[data-chat-scroll="true"]');
      if (scrollContainer) {
        const blockRect = blockRef.current.getBoundingClientRect();
        const containerRect = scrollContainer.getBoundingClientRect();
        pendingCompensationRef.current = {
          scrollContainer,
          prevHeight: blockRef.current.offsetHeight,
          wasTopAboveViewport: blockRect.top < containerRect.top,
        };
      }
    }
    setCollapsed((v) => !v);
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(normalized);
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      // Clipboard unavailable
    }
  };

  return (
    <div
      ref={blockRef}
      data-testid="code-block"
      data-long-code={isLongClosed ? 'true' : 'false'}
      data-collapsed={collapsed ? 'true' : 'false'}
      className="my-3 rounded-[10px]"
      style={{
        backgroundColor: 'var(--bg-tonal-0)',
        border: '1px solid var(--border-card)',
      }}
    >
      {/* Header Bar (position: sticky; top: 0 when >= 48 lines & expanded) */}
      <div
        className={`flex h-[32px] items-center justify-between gap-2 rounded-t-[9px] px-3 text-[11.5px] ${
          isLongClosed && !collapsed ? 'sticky top-0 z-10' : ''
        }`}
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="flex items-center gap-2">
          <span className="font-mono font-medium uppercase" style={{ color: 'var(--fg-muted)' }}>
            {language}
          </span>
          <span className="tabular-nums font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
            {lineCount} lines
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {isLongClosed && (
            <button
              type="button"
              data-testid="code-collapse-btn"
              onClick={handleToggleCollapse}
              className="flex items-center gap-1 rounded-[5px] px-2 py-0.5 text-[11px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
              style={{
                border: '1px solid var(--border-subtle)',
                color: 'var(--fg-secondary)',
              }}
            >
              {collapsed ? <ChevronDown size={12} /> : <ChevronUp size={12} />}
              <span className="tabular-nums">
                {collapsed ? `展开 (${lineCount} 行)` : `折叠 (${lineCount} 行)`}
              </span>
            </button>
          )}

          <button
            type="button"
            onClick={() => void handleCopy()}
            className="flex items-center gap-1 rounded-[5px] px-2 py-0.5 text-[11px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            {copied ? (
              <>
                <Check size={11} style={{ color: 'var(--accent-emerald-solid)' }} />
                <span>已复制</span>
              </>
            ) : (
              <>
                <Copy size={11} />
                <span>复制</span>
              </>
            )}
          </button>
        </div>
      </div>

      {/* Code Content */}
      <div className="relative overflow-hidden rounded-b-[9px]">
        <pre
          className="rev-scroll font-mono-code m-0 overflow-x-auto px-3.5 py-3"
          style={{
            backgroundColor: 'transparent',
            border: 0,
            borderRadius: 0,
            margin: 0,
            color: 'var(--fg-primary)',
          }}
        >
          <code>{displayCode}</code>
        </pre>

        {/* 36px Fade-out Expand Bar when collapsed */}
        {collapsed && isLongClosed && (
          <button
            type="button"
            onClick={handleToggleCollapse}
            className="flex h-[36px] w-full items-center justify-center gap-1.5 text-[11.5px] font-medium transition-colors hover:text-[var(--fg-primary)]"
            style={{
              background:
                'linear-gradient(180deg, transparent 0%, color-mix(in srgb, var(--bg-tonal-0) 92%, transparent) 45%, var(--bg-tonal-1) 100%)',
              borderTop: '1px solid var(--border-subtle)',
              color: 'var(--accent-cobalt-solid)',
            }}
          >
            <ChevronDown size={13} />
            <span className="tabular-nums">
              已折叠 · 点击展开剩余 {lineCount - COLLAPSED_PREVIEW_LINES} 行
            </span>
          </button>
        )}
      </div>
    </div>
  );
}
