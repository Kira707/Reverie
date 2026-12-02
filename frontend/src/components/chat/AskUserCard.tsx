import { useMemo, useState } from 'react';
import { Check, CheckCircle2, HelpCircle, Loader2, SkipForward } from 'lucide-react';
import type { ResolveInteractionRequest } from '@/types/api';
import type { InteractionQuestionItem } from '@/types/ui';

interface AskUserCardProps {
  item: InteractionQuestionItem;
  submitting: boolean;
  onResolve: (suspensionId: string, payload: ResolveInteractionRequest) => void;
}

const STATUS_LABEL: Record<InteractionQuestionItem['status'], string> = {
  pending: '等待你的回复',
  answered: '已提交回复',
  skipped: '已跳过',
  cancelled: '已取消',
  superseded: '已由后续操作取代',
};

/**
 * Interactive Structured Question Card for `interaction/question` (`ask_user` tool):
 * - Supports single-select, multi-select, optional free-text input, and Skip.
 * - Strictly honors frozen backend ResolveInteractionRequest validation:
 *   - answered: covers every question.id (`string[]` for multi_select, `string` for single)
 *   - skipped: omits `payload` completely.
 */
export function AskUserCard({ item, submitting, onResolve }: AskUserCardProps) {
  const [singleAnswers, setSingleAnswers] = useState<Record<string, string>>({});
  const [multiAnswers, setMultiAnswers] = useState<Record<string, string[]>>({});
  const [freeTextByQ, setFreeTextByQ] = useState<Record<string, string>>({});

  const isPending = item.status === 'pending';

  const canSubmit = useMemo(() => {
    if (!isPending || submitting || item.questions.length === 0) return false;
    for (const q of item.questions) {
      if (q.multi_select) {
        const selected = multiAnswers[q.id] ?? [];
        const extra = q.allow_free_text ? (freeTextByQ[q.id] ?? '').trim() : '';
        if (selected.length === 0 && !extra) return false;
      } else {
        const chosen = singleAnswers[q.id] ?? '';
        const extra = q.allow_free_text ? (freeTextByQ[q.id] ?? '').trim() : '';
        if (!chosen && !extra) return false;
      }
    }
    return true;
  }, [isPending, submitting, item.questions, singleAnswers, multiAnswers, freeTextByQ]);

  const handleToggleMulti = (qid: string, opt: string) => {
    setMultiAnswers((prev) => {
      const cur = prev[qid] ?? [];
      const exists = cur.includes(opt);
      return {
        ...prev,
        [qid]: exists ? cur.filter((x) => x !== opt) : [...cur, opt],
      };
    });
  };

  const handleSubmit = () => {
    if (!canSubmit) return;
    const answers: Record<string, string | string[]> = {};
    for (const q of item.questions) {
      const extra = q.allow_free_text ? (freeTextByQ[q.id] ?? '').trim() : '';
      if (q.multi_select) {
        const base = [...(multiAnswers[q.id] ?? [])];
        if (extra && !base.includes(extra)) base.push(extra);
        answers[q.id] = base;
      } else {
        answers[q.id] = extra || singleAnswers[q.id] || '';
      }
    }
    onResolve(item.suspensionId, {
      kind: 'question',
      resolution: 'answered',
      payload: { answers },
    });
  };

  const handleSkip = () => {
    if (!isPending || submitting) return;
    onResolve(item.suspensionId, {
      kind: 'question',
      resolution: 'skipped',
    });
  };

  const settledAnswers =
    !isPending &&
    item.resolutionPayload &&
    typeof item.resolutionPayload.answers === 'object' &&
    item.resolutionPayload.answers !== null
      ? (item.resolutionPayload.answers as Record<string, string | string[]>)
      : null;

  return (
    <div
      data-testid="ask-user-card"
      data-status={item.status}
      className="my-2 overflow-hidden rounded-[14px] transition-opacity"
      style={{
        backgroundColor: 'var(--bg-surface)',
        border: `1px solid ${isPending ? 'var(--accent-cobalt-border)' : 'var(--border-subtle)'}`,
        boxShadow: isPending ? 'var(--shadow-card)' : 'none',
        opacity: isPending ? 1 : 0.78,
      }}
    >
      {/* Header */}
      <div
        className="flex items-center justify-between gap-2 px-4 py-2.5"
        style={{
          backgroundColor: isPending ? 'var(--accent-cobalt-soft)' : 'var(--bg-rail)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <span
          className="flex items-center gap-1.5 text-[12.5px] font-medium"
          style={{
            color: isPending ? 'var(--accent-cobalt-solid)' : 'var(--fg-secondary)',
          }}
        >
          {isPending ? <HelpCircle size={14} /> : <CheckCircle2 size={14} />}
          <span>助手需要你的确认</span>
        </span>
        <span
          className="rounded-full px-2 py-0.5 text-[11px] font-medium"
          style={{
            backgroundColor: 'var(--bg-surface)',
            color: isPending ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
          }}
        >
          {STATUS_LABEL[item.status]}
        </span>
      </div>

      {/* Questions List */}
      <div className="space-y-4 px-4 py-3.5">
        {item.questions.map((q, idx) => {
          const settledVal = settledAnswers?.[q.id];
          return (
            <div key={q.id} className="space-y-2">
              <div className="text-[13.5px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                {item.questions.length > 1 ? `${idx + 1}. ` : ''}
                {q.question}
                {q.multi_select && (
                  <span className="ml-1.5 text-[11.5px] font-normal" style={{ color: 'var(--fg-muted)' }}>
                    （可多选）
                  </span>
                )}
              </div>

              {!isPending ? (
                <div className="text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  {settledVal !== undefined
                    ? Array.isArray(settledVal)
                      ? settledVal.join('、')
                      : String(settledVal)
                    : STATUS_LABEL[item.status]}
                </div>
              ) : (
                <>
                  {q.options.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {q.options.map((opt) => {
                        const selected = q.multi_select
                          ? (multiAnswers[q.id] ?? []).includes(opt)
                          : singleAnswers[q.id] === opt && !(freeTextByQ[q.id] ?? '').trim();

                        return (
                          <button
                            key={opt}
                            type="button"
                            onClick={() => {
                              if (q.multi_select) {
                                handleToggleMulti(q.id, opt);
                              } else {
                                setSingleAnswers((prev) => ({ ...prev, [q.id]: opt }));
                                setFreeTextByQ((prev) => ({ ...prev, [q.id]: '' }));
                              }
                            }}
                            className="inline-flex items-center gap-1.5 rounded-[9px] px-3 py-1.5 text-[12.5px] transition-all"
                            style={{
                              backgroundColor: selected
                                ? 'var(--accent-cobalt-soft)'
                                : 'var(--bg-subtle)',
                              color: selected
                                ? 'var(--accent-cobalt-solid)'
                                : 'var(--fg-primary)',
                              boxShadow: selected
                                ? 'inset 0 0 0 1.5px var(--accent-cobalt-solid)'
                                : 'none',
                            }}
                          >
                            {selected && <Check size={12} />}
                            <span>{opt}</span>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {q.allow_free_text && (
                    <input
                      type="text"
                      value={freeTextByQ[q.id] ?? ''}
                      onChange={(e) =>
                        setFreeTextByQ((prev) => ({ ...prev, [q.id]: e.target.value }))
                      }
                      placeholder={
                        q.options.length > 0 ? '或输入补充说明 / 自定义回答…' : '请输入你的回答…'
                      }
                      className="h-9 w-full rounded-[9px] px-3 text-[13px] outline-none"
                      style={{
                        backgroundColor: 'var(--bg-subtle)',
                        color: 'var(--fg-primary)',
                      }}
                    />
                  )}
                </>
              )}
            </div>
          );
        })}

        {isPending && (
          <div
            className="flex items-center justify-end gap-2 pt-2"
            style={{ borderTop: '1px solid var(--border-subtle)' }}
          >
            <button
              type="button"
              data-testid="ask-user-skip-btn"
              disabled={submitting}
              onClick={handleSkip}
              className="inline-flex h-8 items-center gap-1 rounded-[8px] px-3 text-[12.5px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-45"
              style={{ color: 'var(--fg-secondary)' }}
            >
              <SkipForward size={13} />
              <span>跳过</span>
            </button>
            <button
              type="button"
              data-testid="ask-user-submit-btn"
              disabled={!canSubmit}
              onClick={handleSubmit}
              className="inline-flex h-8 items-center gap-1.5 rounded-[8px] px-4 text-[12.5px] font-medium text-white transition-opacity hover:opacity-95 disabled:opacity-45"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            >
              {submitting && <Loader2 size={12} className="animate-rev-spin" />}
              <span>提交并继续</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
