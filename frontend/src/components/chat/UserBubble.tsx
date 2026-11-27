import { Paperclip } from 'lucide-react';
import type { UserAttachment } from '@/types/events';

interface UserBubbleProps {
  content: string;
  attachments: UserAttachment[];
  seq: number;
  isSynthetic?: boolean;
}

export function UserBubble({ content, attachments, seq, isSynthetic }: UserBubbleProps) {
  if (isSynthetic) {
    return (
      <div className="my-2 flex justify-center">
        <div
          className="flex max-w-full items-center gap-2 rounded-full px-3 py-1 text-[11.5px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            border: '1px solid var(--accent-amber-border)',
            color: 'var(--accent-amber-solid)',
          }}
        >
          <span className="font-mono">[系统续跑核验]</span>
          <span className="truncate" style={{ color: 'var(--fg-secondary)' }}>
            {content}
          </span>
        </div>
      </div>
    );
  }

  return (
    <div className="group flex justify-end">
      <div className="flex max-w-[82%] flex-col items-end gap-1.5">
        {attachments.length > 0 && (
          <div className="flex flex-wrap justify-end gap-1.5">
            {attachments.map((att, idx) => {
              const label = att.name ?? att.path ?? `附件 ${idx + 1}`;
              return (
                <span
                  key={`${label}-${idx}`}
                  className="inline-flex h-[24px] items-center gap-1 rounded-full px-2.5 text-[11.5px]"
                  style={{
                    backgroundColor: 'var(--bg-tonal-3)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-secondary)',
                  }}
                >
                  <Paperclip size={11} style={{ color: 'var(--fg-muted)' }} />
                  <span className="max-w-[200px] truncate font-mono">{label}</span>
                </span>
              );
            })}
          </div>
        )}

        <div
          className="rounded-[12px_12px_4px_12px] px-3.5 py-2.5 text-[14px] leading-[1.7] whitespace-pre-wrap break-words"
          style={{
            backgroundColor: 'var(--user-bubble-bg)',
            border: '1px solid var(--border-card)',
            boxShadow: 'var(--bevel-specular)',
            color: 'var(--fg-primary)',
          }}
        >
          {content}
        </div>

        <span
          className="tabular-nums font-mono text-[10.5px] opacity-0 transition-opacity group-hover:opacity-100"
          style={{ color: 'var(--fg-placeholder)' }}
        >
          #{seq}
        </span>
      </div>
    </div>
  );
}
