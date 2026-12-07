import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, ShieldAlert, Terminal } from 'lucide-react';
import { InlineDiffView } from './InlineDiffView';
import type { ToolCallItem } from '@/types/ui';

interface HitlApprovalCardProps {
  item: ToolCallItem;
  isPrimaryPending: boolean;
  submitting: boolean;
  onApprove: (callId: string) => void;
  onDeny: (callId: string, reason: string) => void;
}

function parseApprovalPayload(raw: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(raw);
    return value && typeof value === 'object' && !Array.isArray(value)
      ? value as Record<string, unknown>
      : {};
  } catch {
    return {};
  }
}

function MutationPreview({ item, args }: { item: ToolCallItem; args: Record<string, unknown> }) {
  const isEdit = item.name === 'edit';
  const previous = isEdit ? args.old_text : item.previousContent;
  const next = isEdit ? args.new_text : args.content;
  const sides = [
    { label: '旧值', value: previous, empty: previous === null ? '文件尚未创建' : '当前文件内容未记录',
      color: 'var(--fg-coral)', surface: 'var(--accent-coral-soft)' },
    { label: '新值', value: next, empty: '无内容', color: 'var(--fg-emerald)',
      surface: 'var(--accent-emerald-soft)' },
  ];
  return (
    <div className="mt-3 space-y-1.5">
      <div className="flex min-w-0 items-baseline gap-2 text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
        <span className="shrink-0">目标路径</span>
        <code className="min-w-0 [overflow-wrap:anywhere]">{String(args.path ?? '')}</code>
      </div>
      {item.previewDiff ? (
        <InlineDiffView uiDiff={item.previewDiff} preview />
      ) : (
      <div className="grid min-w-0 gap-1.5 sm:grid-cols-2">
        {sides.map(({ label, value, empty, color, surface }) => (
          <div key={label} className="min-w-0 rounded-lg px-2.5 py-1.5" style={{ backgroundColor: surface }}>
            <div
              className="rev-scroll font-mono-code mt-0.5 max-h-20 overflow-auto whitespace-pre-wrap
                text-[12px] [overflow-wrap:anywhere]"
              style={{ color: 'var(--fg-primary)' }}
            >
              <span className="me-2 font-sans text-[11.5px] font-medium" style={{ color }}>{label}</span>
              <code>{typeof value !== 'string' ? empty : value === '' ? '（空内容）' : value.slice(0, 4096)}</code>
              {(typeof value === 'string' && value.length > 4096) ||
                (label === '旧值' && item.previousTruncated) ? '\n…（预览已截断）' : null}
            </div>
          </div>
        ))}
      </div>
      )}
    </div>
  );
}

/**
 * HITL Human-in-the-Loop Approval Card (§4.3 #4).
 * Supports Enter (approve) and Esc (deny) shortcuts when awaiting decision.
 */
export function HitlApprovalCard({
  item,
  isPrimaryPending,
  submitting,
  onApprove,
  onDeny,
}: HitlApprovalCardProps) {
  const [reason, setReason] = useState('');
  const args = useMemo(() => parseApprovalPayload(item.argumentsRaw), [item.argumentsRaw]);
  const mutation = item.name === 'edit' || item.name === 'write';
  const fetchDestination = item.name === 'web_fetch' && typeof args.save_to === 'string' ? args.save_to : null;
  const command = typeof args.command === 'string' ? args.command
    : Array.isArray(args.argv) ? args.argv.map(String).join(' ')
    : typeof args.code === 'string' ? args.code : null;
  const impact = item.name === 'edit' ? '批准后将替换目标文件中的指定文本。'
    : item.name === 'write' ? '批准后将创建文件或覆盖目标文件的全部内容。'
    : fetchDestination ? '批准后将下载网页原文，并创建或覆盖目标文件。'
    : item.name === 'run_command' || item.name === 'run_python' ? '批准后将在项目沙箱中执行以下操作。'
    : '批准后将执行此工具调用。';

  useEffect(() => {
    if (!isPrimaryPending || submitting) return;

    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const interactive = target?.closest('button, summary, a, input, textarea, select, [contenteditable]');

      if (e.key === 'Escape') {
        e.preventDefault();
        onDeny(item.id, reason.trim() || '用户快捷键拒绝执行');
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !interactive) {
        e.preventDefault();
        onApprove(item.id);
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isPrimaryPending, submitting, item.id, reason, onApprove, onDeny]);

  return (
    <div
      data-testid="hitl-approval-card"
      className="my-2.5 overflow-hidden rounded-[14px] p-4"
      style={{
        backgroundColor: 'var(--bg-tonal-3)',
        border: '1px solid rgba(242, 184, 75, 0.45)',
        boxShadow: 'var(--shadow-card)',
        backgroundImage:
          'radial-gradient(80% 48px at 50% 0%, rgba(242, 184, 75, 0.10), transparent)',
      }}
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2">
          <div
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[8px]"
            style={{
              backgroundColor: 'var(--accent-amber-soft)',
              border: '1px solid var(--accent-amber-border)',
              color: 'var(--accent-amber-solid)',
            }}
          >
            <AlertTriangle size={14} />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-[13px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
                等待人工批准执行
              </span>
              <span
                className="rounded-[4px] px-1.5 py-0.5 font-mono text-[10.5px] font-semibold"
                style={{
                  backgroundColor: 'var(--accent-amber-soft)',
                  border: '1px solid var(--accent-amber-border)',
                  color: 'var(--accent-amber-solid)',
                }}
              >
                {item.name}
              </span>
            </div>
            <p className="mt-0.5 text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
              {impact}
            </p>
          </div>
        </div>

        <ShieldAlert size={14} style={{ color: 'var(--accent-amber-solid)' }} />
      </div>

      {mutation && <MutationPreview item={item} args={args} />}
      {fetchDestination && (
        <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-1 text-[12px] text-[var(--fg-secondary)]">
          <dt>来源网址</dt>
          <dd className="[overflow-wrap:anywhere]"><code>{String(args.url ?? '')}</code></dd>
          <dt>目标路径</dt>
          <dd className="[overflow-wrap:anywhere]"><code>{fetchDestination}</code></dd>
        </dl>
      )}
      {command && (
        <div className="mt-3 flex items-start gap-1.5 rounded-lg bg-[var(--bg-tonal-0)] p-2.5"
          style={{ color: 'var(--fg-secondary)' }}>
          <Terminal size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
          <pre className="rev-scroll font-mono-code max-h-32 overflow-auto whitespace-pre-wrap
            [overflow-wrap:anywhere]">{command}</pre>
        </div>
      )}
      <details className="mt-2 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
        <summary className="w-fit cursor-pointer rounded px-1 py-0.5">原始调用参数</summary>
        <pre className="rev-scroll font-mono-code mt-1 max-h-40 overflow-auto whitespace-pre-wrap
          rounded-lg bg-[var(--bg-tonal-0)] p-2 [overflow-wrap:anywhere]">
          {item.argumentsRaw}
        </pre>
      </details>

      {/* Feedback & Actions */}
      <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
        <input
          type="text"
          aria-label="拒绝原因（可选）"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="拒绝时可选填写原因或替代指令…"
          disabled={submitting}
          className="h-8 min-w-[160px] flex-1 rounded-[6px] px-2.5 text-[12px] outline-none"
          style={{
            backgroundColor: 'var(--bg-tonal-0)',
            border: '1px solid var(--border-card)',
            color: 'var(--fg-primary)',
          }}
        />
        <button
          type="button"
          disabled={submitting}
          onClick={() => onDeny(item.id, reason.trim() || '用户拒绝执行')}
          className="h-8 rounded-[7px] px-3 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
          style={{
            border: '1px solid var(--border-strong)',
            color: 'var(--fg-secondary)',
          }}
        >
          拒绝并反馈 (Esc)
        </button>
        <button
          type="button"
          disabled={submitting}
          onClick={() => onApprove(item.id)}
          className="h-8 rounded-[7px] px-3.5 text-[12px] font-semibold text-black transition-opacity hover:opacity-90 disabled:opacity-50"
          style={{
            backgroundColor: 'var(--accent-amber-solid)',
            boxShadow: 'var(--bevel-specular)',
          }}
        >
          批准继续执行 (Enter)
        </button>
      </div>
    </div>
  );
}
