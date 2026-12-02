import { useLayoutEffect, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Copy, Paperclip } from 'lucide-react';
import { formatRelativeTime } from '@/core/formatTime';
import type { UserAttachment } from '@/types/events';

const COLLAPSE_HEIGHT_THRESHOLD_PX = 236;
const COLLAPSE_LINE_THRESHOLD = 8;

interface UserBubbleProps {
  content: string;
  attachments: UserAttachment[];
  timeMs?: number;
  isLastUserMessage?: boolean;
  isSynthetic?: boolean;
}

/**
 * Right-aligned pure-white (light) / soft-dark (dark) pill bubble with soft diffuse shadow.
 * Auto-collapses long user prompts (>8 lines or >236px) with a smooth bottom fade mask
 * and expand/collapse toggle (USR-05).
 */
export function UserBubble({
  content,
  attachments,
  timeMs,
  isLastUserMessage = false,
  isSynthetic = false,
}: UserBubbleProps) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [isOverflowing, setIsOverflowing] = useState(
    () => content.split('\n').length > COLLAPSE_LINE_THRESHOLD || content.length > 480,
  );
  const contentRef = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    const lineCount = content.split('\n').length;
    const overflows =
      lineCount > COLLAPSE_LINE_THRESHOLD || el.scrollHeight > COLLAPSE_HEIGHT_THRESHOLD_PX;
    setIsOverflowing(overflows);
  }, [content]);

  if (isSynthetic) {
    return (
      <div className="my-2 flex justify-center">
        <div
          className="flex max-w-full items-center gap-2 rounded-full px-3 py-1 text-[12px]"
          style={{
            backgroundColor: 'var(--bg-subtle)',
            color: 'var(--fg-muted)',
          }}
        >
          <span>系统续跑核验</span>
          <span className="truncate">{content}</span>
        </div>
      </div>
    );
  }

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard failures
    }
  };

  const shouldClamp = isOverflowing && !expanded;

  return (
    <div className="group flex justify-end">
      <div className="flex max-w-[78%] flex-col items-end gap-1.5">
        {attachments.length > 0 && (
          <div className="flex flex-wrap justify-end gap-1.5">
            {attachments.map((att, idx) => {
              const label = att.name ?? att.path ?? `附件 ${idx + 1}`;
              return (
                <span
                  key={`${label}-${idx}`}
                  className="inline-flex h-[26px] items-center gap-1.5 rounded-full px-3 text-[12px]"
                  style={{
                    backgroundColor: 'var(--bg-surface)',
                    boxShadow: 'var(--shadow-bubble)',
                    color: 'var(--fg-secondary)',
                  }}
                >
                  <Paperclip size={11} style={{ color: 'var(--fg-muted)' }} />
                  <span className="max-w-[200px] truncate">{label}</span>
                </span>
              );
            })}
          </div>
        )}

        <div
          data-testid="user-message-bubble"
          data-collapsed={shouldClamp ? 'true' : 'false'}
          className="relative overflow-hidden rounded-[20px] px-4 py-2.5 text-[14.5px] leading-[1.68]"
          style={{
            backgroundColor: 'var(--user-bubble-bg)',
            boxShadow: 'var(--shadow-bubble)',
            color: 'var(--fg-primary)',
          }}
        >
          <div
            ref={contentRef}
            className="whitespace-pre-wrap break-words"
            style={
              shouldClamp
                ? { maxHeight: `${COLLAPSE_HEIGHT_THRESHOLD_PX - 28}px`, overflow: 'hidden' }
                : undefined
            }
          >
            {content}
          </div>

          {shouldClamp && (
            <div
              className="pointer-events-none absolute inset-x-0 bottom-0 h-14"
              style={{
                background:
                  'linear-gradient(to bottom, transparent 0%, var(--user-bubble-bg) 82%)',
              }}
            />
          )}

          {isOverflowing && (
            <div className={shouldClamp ? 'relative z-10 -mt-1 flex justify-end pt-1' : 'mt-1.5 flex justify-end'}>
              <button
                type="button"
                data-testid="user-bubble-toggle-btn"
                onClick={() => setExpanded((v) => !v)}
                className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  color: 'var(--accent-cobalt-solid)',
                }}
              >
                {expanded ? (
                  <>
                    <ChevronUp size={12} />
                    <span>收起</span>
                  </>
                ) : (
                  <>
                    <ChevronDown size={12} />
                    <span>展开全部</span>
                  </>
                )}
              </button>
            </div>
          )}
        </div>

        {isLastUserMessage && (
          <div
            data-testid="last-user-hover-actions"
            className="flex items-center gap-2 pr-1 text-[11.5px] opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100"
            style={{ color: 'var(--fg-muted)' }}
          >
            {timeMs ? (
              <span className="tabular-nums">{formatRelativeTime(timeMs, true)}</span>
            ) : null}
            <button
              type="button"
              onClick={() => void handleCopy()}
              className="inline-flex items-center gap-1 rounded-[6px] px-1.5 py-0.5 transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
              aria-label="复制消息"
            >
              {copied ? (
                <>
                  <Check size={12} style={{ color: 'var(--accent-emerald-solid)' }} />
                  <span>已复制</span>
                </>
              ) : (
                <>
                  <Copy size={12} />
                  <span>复制</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
