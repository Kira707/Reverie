import { useId, useRef, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';
import { Check, Flag, X } from 'lucide-react';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { useSessionStore } from '@/stores/sessionStore';
import type { FeedbackCategory } from '@/types/api';

const categories: Record<FeedbackCategory, string> = {
  fact_or_citation: '事实/引用不准',
  clarification: '乱问/不问',
  tool_retry: '工具重试笨拙',
  memory_preference: '漏记/错记偏好',
  delivery_quality: '交付质量差',
};

const control = 'w-full rounded-[10px] bg-[var(--bg-subtle)] px-3 py-2 text-[13px] text-[var(--fg-primary)]';
const iconButton = 'flex h-7 w-7 shrink-0 items-center justify-center rounded-[7px] text-[var(--fg-secondary)] transition-[background-color,transform] duration-150 hover:bg-[var(--hover-wash)] active:scale-[0.97] motion-reduce:transition-none';

export function MessageFeedback({ sessionId, turnId, headSeq }: { sessionId: string; turnId: string; headSeq: number }) {
  const id = useId();
  const opener = useRef<HTMLButtonElement>(null);
  const save = useSessionStore((state) => state.saveMessageFeedback);
  const receipt = useSessionStore((state) => state.activeSessionDetail?.id === sessionId
    ? state.activeSessionDetail.feedback?.find((item) => item.turn_id === turnId && item.head_seq === headSeq)
    : undefined);
  const [open, setOpen] = useState(false);
  const [category, setCategory] = useState<FeedbackCategory | ''>('');
  const [expectation, setExpectation] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  const unchanged = receipt?.category === category && receipt.expectation === expectation.trim();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!category || !expectation.trim() || submitting || unchanged) return;
    setSubmitting(true);
    setError('');
    try {
      const result = await save(sessionId, { turn_id: turnId, head_seq: headSeq, category, expectation });
      setCategory(result.category);
      setExpectation(result.expectation);
      setSaved(true);
    } catch {
      setError('反馈提交失败，请重试。');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <button ref={opener} type="button" className={iconButton} aria-haspopup="dialog"
        aria-label={receipt ? '查看反馈回执' : '反馈问题'} title={receipt ? '反馈已提交' : '反馈问题'}
        onClick={() => {
          setCategory(receipt?.category ?? '');
          setExpectation(receipt?.expectation ?? '');
          setSaved(Boolean(receipt));
          setError('');
          setOpen(true);
        }}>
        {receipt ? <Check size={14} aria-hidden="true" /> : <Flag size={14} aria-hidden="true" />}
      </button>
      {open && createPortal(
        <AccessibleDialog className="fixed inset-0 z-50 grid place-items-center bg-black/30 p-4"
          aria-labelledby={`${id}-title`} onClose={() => setOpen(false)} returnFocus={opener.current}>
          <section className="optical-popover w-full max-w-[400px] max-h-full overflow-auto rounded-[16px] p-4 text-[var(--fg-primary)]">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 id={`${id}-title`} className="text-[15px] font-semibold">反馈问题</h2>
              <button type="button" className={iconButton} aria-label="关闭反馈" onClick={() => setOpen(false)}>
                <X size={15} aria-hidden="true" />
              </button>
            </div>
            {saved && unchanged && (
              <div role="status" className="mb-3 flex items-center gap-2 rounded-[10px] bg-[var(--bg-subtle)] p-3 text-[13px]">
                <Check size={16} className="text-[var(--fg-emerald)]" aria-hidden="true" />
                反馈已提交。感谢你说明哪里可以改进。
              </div>
            )}
              <form className="space-y-3" onSubmit={(event) => void submit(event)}>
                <label className="block space-y-1 text-[13px]">
                  <span>问题类别</span>
                  <select className={control} required data-dialog-focus value={category} disabled={submitting}
                    onChange={(event) => setCategory(event.target.value as FeedbackCategory | '')}>
                    <option value="">选择类别</option>
                    {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </label>
                <label className="block space-y-1 text-[13px]">
                  <span>你原本期待怎样的回复？</span>
                  <textarea className={`${control} resize-y`} required rows={3} maxLength={280} disabled={submitting}
                    value={expectation} onChange={(event) => setExpectation(event.target.value)} />
                </label>
                {error && <p role="alert" className="text-[13px] text-[var(--fg-coral)]">{error}</p>}
                <div className="flex justify-end">
                  <button type="submit" disabled={submitting || !category || !expectation.trim() || unchanged}
                    className="h-9 rounded-[9px] bg-[var(--accent-cobalt-soft)] px-3 text-[13px] font-medium text-[var(--fg-cobalt)] hover:bg-[var(--hover-wash-strong)] active:scale-[0.97] disabled:opacity-55">
                    {submitting ? '正在提交…' : receipt ? '保存修改' : '提交反馈'}
                  </button>
                </div>
              </form>
          </section>
        </AccessibleDialog>, document.body,
      )}
    </>
  );
}
