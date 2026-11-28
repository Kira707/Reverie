import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, ShieldAlert, Terminal } from 'lucide-react';
import type { ToolCallItem } from '@/types/ui';

interface HitlApprovalCardProps {
  item: ToolCallItem;
  isPrimaryPending: boolean;
  submitting: boolean;
  onApprove: (callId: string) => void;
  onDeny: (callId: string, reason: string) => void;
}

function formatApprovalPayload(raw: string): { commandLine: string | null; pretty: string } {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (Array.isArray(parsed.argv) && parsed.argv.length > 0) {
      return {
        commandLine: parsed.argv.map((x) => String(x)).join(' '),
        pretty: JSON.stringify(parsed, null, 2),
      };
    }
    if (typeof parsed.code === 'string') {
      return {
        commandLine: null,
        pretty: parsed.code,
      };
    }
    return { commandLine: null, pretty: JSON.stringify(parsed, null, 2) };
  } catch {
    return { commandLine: null, pretty: raw };
  }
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
  const payload = useMemo(() => formatApprovalPayload(item.argumentsRaw), [item.argumentsRaw]);

  useEffect(() => {
    if (!isPrimaryPending || submitting) return;

    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      const isTextInput =
        tag === 'textarea' ||
        tag === 'select' ||
        (tag === 'input' && target?.getAttribute('data-hitl-reason') !== 'true');

      if (e.key === 'Escape') {
        e.preventDefault();
        onDeny(item.id, reason.trim() || '用户快捷键拒绝执行');
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !isTextInput) {
        if (target?.getAttribute('data-hitl-reason') === 'true') return;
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
              {item.approvalPermission && (
                <span className="font-mono text-[10.5px] uppercase" style={{ color: 'var(--fg-muted)' }}>
                  {item.approvalPermission}
                </span>
              )}
            </div>
            {item.approvalReason && (
              <p className="mt-0.5 text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
                {item.approvalReason}
              </p>
            )}
          </div>
        </div>

        <ShieldAlert size={14} style={{ color: 'var(--accent-amber-solid)' }} />
      </div>

      {/* Command / Arguments Code Trough */}
      <div
        className="mt-3 rounded-[10px] p-3"
        style={{
          backgroundColor: 'var(--bg-tonal-0)',
          border: '1px solid var(--border-subtle)',
        }}
      >
        {payload.commandLine && (
          <div className="mb-2 flex items-center gap-1.5 font-mono text-[12.5px] font-medium" style={{ color: 'var(--accent-amber-solid)' }}>
            <Terminal size={12} className="shrink-0" />
            <span className="break-all">{payload.commandLine}</span>
          </div>
        )}
        <pre
          className="rev-scroll font-mono-code max-h-[200px] overflow-auto whitespace-pre-wrap break-words"
          style={{ color: 'var(--fg-secondary)' }}
        >
          {payload.pretty}
        </pre>
      </div>

      {/* Feedback & Actions */}
      <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
        <input
          type="text"
          data-hitl-reason="true"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="拒绝时可选填写原因或替代指令…"
          disabled={submitting}
          className="h-8 min-w-[200px] flex-1 rounded-[6px] px-2.5 text-[12px] outline-none"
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
