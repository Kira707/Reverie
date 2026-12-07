import { useState } from 'react';
import { AlertCircle, CheckCircle2, ChevronDown, ClipboardList, PenLine } from 'lucide-react';
import type { ToolCallItem } from '@/types/ui';

interface PlanCardProps {
  item: ToolCallItem;
  submitting: boolean;
  onApprove?: (callId: string) => void;
  onRequestModify?: (callId: string, feedback: string) => void;
}

/**
 * Plan Mode Approval Card (§4.3 #5).
 * Displays proposal title, numbered steps[], risks[] box, and approve/modify controls.
 */
export function PlanCard({ item, submitting, onApprove, onRequestModify }: PlanCardProps) {
  const [feedback, setFeedback] = useState('');
  const [showModifyInput, setShowModifyInput] = useState(false);

  const proposal = item.planProposal ?? {
    title: '执行方案确认',
    steps: [],
    risks: [],
  };
  const isPending = item.status === 'awaiting_approval';
  const canResolve = isPending && onApprove && onRequestModify;
  const isApproved = item.resolutionStatus === 'approved' || (item.status === 'success' && !item.isError);

  return (
    <details
      open={isPending || undefined}
      data-testid="plan-approval-card"
      className="group my-2.5 overflow-hidden rounded-[14px]"
      style={{
        backgroundColor: 'var(--bg-tonal-3)',
        border: '1px solid var(--accent-iris-border)',
        boxShadow: 'var(--shadow-card)',
      }}
    >
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 rounded-[13px] px-3 py-2.5 transition-colors hover:bg-[var(--hover-wash)] [&::-webkit-details-marker]:hidden">
        <span className="flex min-w-0 items-center gap-2.5">
          <div
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[8px]"
            style={{
              backgroundColor: 'var(--accent-iris-soft)',
              border: '1px solid var(--accent-iris-border)',
              color: 'var(--accent-iris-solid)',
            }}
          >
            <ClipboardList size={14} />
          </div>
          <span className="min-w-0 text-[13px] font-semibold text-[var(--fg-primary)] [overflow-wrap:anywhere]">
            {proposal.title}
          </span>
        </span>

        <span className="flex shrink-0 items-center gap-2">
          <span
            className="shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-medium"
            style={
              isApproved
                ? {
                    backgroundColor: 'var(--accent-emerald-soft)',
                    border: '1px solid var(--accent-emerald-border)',
                    color: 'var(--fg-emerald)',
                  }
                : isPending
                  ? {
                      backgroundColor: 'var(--accent-iris-soft)',
                      border: '1px solid var(--accent-iris-border)',
                      color: 'var(--fg-iris)',
                    }
                  : {
                      backgroundColor: 'var(--accent-coral-soft)',
                      border: '1px solid var(--accent-coral-border)',
                      color: 'var(--fg-coral)',
                    }
            }
          >
            {isApproved ? '已批准' : isPending ? '等待计划审批' : item.status === 'running' ? '提交中' :
              item.resolutionStatus === 'denied' ? '已退回修改' : '未获批准'}
          </span>
          <ChevronDown aria-hidden="true" size={14} className="text-[var(--fg-muted)] transition-transform group-open:rotate-180 motion-reduce:transition-none" />
        </span>
      </summary>
      <div className="px-3 pb-3">

        {/* Section 2: Numbered Steps */}
        {proposal.steps.length > 0 && (
          <ol
            className="mt-3.5 space-y-1.5 rounded-[10px] p-3 text-[13px]"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-subtle)',
            }}
          >
            {proposal.steps.map((step, idx) => (
              <li key={`${idx}-${step.slice(0, 16)}`} className="flex items-start gap-2.5">
                <span
                  className="tabular-nums mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full font-mono text-[11px] font-semibold"
                  style={{
                    backgroundColor: 'var(--accent-iris-soft)',
                    color: 'var(--fg-iris)',
                  }}
                >
                  {idx + 1}
                </span>
                <span className="leading-[1.6]" style={{ color: 'var(--fg-primary)' }}>
                  {step}
                </span>
              </li>
            ))}
          </ol>
        )}

        {/* Section 3: Risks & Boundaries */}
        {proposal.risks.length > 0 && (
          <div
            className="mt-2.5 rounded-[10px] p-3 text-[12px]"
            style={{
              backgroundColor: 'var(--accent-amber-soft)',
              border: '1px solid var(--accent-amber-border)',
            }}
          >
            <div
              className="mb-1 flex items-center gap-1.5 font-semibold"
              style={{ color: 'var(--fg-amber)' }}
            >
              <AlertCircle size={13} />
              <span>潜在风险与边界提示</span>
            </div>
            <ul className="space-y-1 pl-4 list-disc" style={{ color: 'var(--fg-secondary)' }}>
              {proposal.risks.map((risk, idx) => (
                <li key={`${idx}-${risk.slice(0, 16)}`}>{risk}</li>
              ))}
            </ul>
          </div>
        )}

        {/* Action Controls when pending */}
        {canResolve && (
          <div className="mt-3.5 space-y-2">
            {showModifyInput && (
              <input
                type="text"
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="输入方案修改意见（可选，留空将退回并聚焦底部输入框）…"
                className="h-8 w-full rounded-[6px] px-2.5 text-[12px] outline-none"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-primary)',
                }}
              />
            )}
            <div className="flex flex-wrap items-center justify-end gap-2">
              <button
                type="button"
                disabled={submitting}
                onClick={() => {
                  if (!showModifyInput) {
                    setShowModifyInput(true);
                    return;
                  }
                  onRequestModify(
                    item.id,
                    feedback.trim() || '请按我接下来的补充意见修订方案后再重新提交',
                  );
                }}
                className="flex h-8 items-center gap-1.5 rounded-[7px] px-3 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
                style={{
                  border: '1px solid var(--border-strong)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <PenLine size={12} />
                <span>{showModifyInput ? '确认退回修改' : '要求修改方案'}</span>
              </button>

              <button
                type="button"
                disabled={submitting}
                onClick={() => onApprove(item.id)}
                className="flex h-8 items-center gap-1.5 rounded-[7px] px-3.5 text-[12px] font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
                style={{
                  backgroundColor: 'var(--accent-iris-solid)',
                  boxShadow: 'var(--bevel-specular)',
                }}
              >
                <CheckCircle2 size={13} />
                <span>批准方案并解锁执行</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}
