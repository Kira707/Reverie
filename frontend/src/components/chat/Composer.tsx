import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Paperclip, RotateCcw, Square, Target, X } from 'lucide-react';
import { inferModelProfile } from '@/core/eventProjector';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ContextWaterline, ReasoningEffort } from '@/types/ui';
import { ContextWindowBar } from './ContextWindowBar';

interface ComposerProps {
  projectId: string | null;
  waterline: ContextWaterline;
  canRollback: boolean;
  activeModel: string;
  fallbackEstimatedTokens: number;
  fallbackCachedPrefixTokens: number;
  fallbackContextWindow: number;
}

const EFFORT_OPTIONS: Array<{ value: ReasoningEffort; label: string }> = [
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Med' },
  { value: 'high', label: 'High' },
];

export function Composer({
  projectId,
  waterline,
  canRollback,
  activeModel,
  fallbackEstimatedTokens,
  fallbackCachedPrefixTokens,
  fallbackContextWindow,
}: ComposerProps) {
  const {
    composerDraft,
    setComposerDraft,
    pendingAttachments,
    addPendingAttachment,
    removePendingAttachment,
    reasoningEffort,
    setReasoningEffort,
    goalContract,
    setGoalContract,
    isStreaming,
    compacting,
    sendMessage,
    interruptActiveTurn,
    rollbackLastTurn,
    compactSession,
  } = useSessionStore();
  const { uploadFile } = useProjectStore();
  const { mode, composerFocusNonce, openInspectorTab, showToast } = useUiStore();

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  const supportsReasoning = inferModelProfile(activeModel).supportsReasoning;

  // Auto-resize textarea height cleanly without thrashing
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [composerDraft]);

  // Focus textarea when requested by PlanCard "要求修改方案"
  useEffect(() => {
    if (composerFocusNonce > 0) {
      textareaRef.current?.focus();
    }
  }, [composerFocusNonce]);

  const handleSend = () => {
    if (!composerDraft.trim() || isStreaming) return;
    void sendMessage(composerDraft);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !projectId) return;
    setUploading(true);
    try {
      const uploaded = await uploadFile(projectId, file);
      addPendingAttachment({
        name: file.name,
        path: uploaded.path,
        size_bytes: uploaded.size_bytes,
      });
      showToast(`已上传至工作区：${uploaded.path}`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '文件上传失败', 'error');
    } finally {
      setUploading(false);
    }
  };

  const criteriaString = goalContract.acceptance_criteria.join('; ');

  return (
    <div className="shrink-0 px-4 pb-4 pt-2">
      {/* Goal Mode Contract Bar above Composer (§4.2 #1) */}
      {mode === 'goal' && (
        <div
          data-testid="goal-contract-bar"
          className="mx-auto mb-2 flex w-full max-w-[780px] flex-wrap items-center gap-2 rounded-[10px] px-3 py-1.5 text-[11.5px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            border: '1px solid var(--accent-amber-border)',
          }}
        >
          <span className="flex shrink-0 items-center gap-1 font-semibold" style={{ color: 'var(--accent-amber-solid)' }}>
            <Target size={12} />
            <span>目标契约</span>
          </span>

          <label className="flex items-center gap-1" style={{ color: 'var(--fg-secondary)' }}>
            <span>步数上限</span>
            <input
              type="number"
              min={1}
              max={100}
              value={goalContract.max_steps}
              onChange={(e) =>
                setGoalContract({ max_steps: Math.max(1, Number.parseInt(e.target.value, 10) || 25) })
              }
              className="tabular-nums h-6 w-14 rounded-[5px] px-1.5 text-right font-mono text-[11.5px] outline-none"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-card)',
                color: 'var(--fg-primary)',
              }}
            />
          </label>

          <label className="flex items-center gap-1" style={{ color: 'var(--fg-secondary)' }}>
            <span>费用上限($)</span>
            <input
              type="number"
              min={0.05}
              max={50}
              step={0.1}
              value={goalContract.max_cost_usd}
              onChange={(e) =>
                setGoalContract({
                  max_cost_usd: Math.max(0.05, Number.parseFloat(e.target.value) || 1.0),
                })
              }
              className="tabular-nums h-6 w-16 rounded-[5px] px-1.5 text-right font-mono text-[11.5px] outline-none"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-card)',
                color: 'var(--fg-primary)',
              }}
            />
          </label>

          <input
            type="text"
            value={criteriaString}
            onChange={(e) =>
              setGoalContract({
                acceptance_criteria: e.target.value
                  .split(/[;；]/)
                  .map((s) => s.trim())
                  .filter(Boolean),
              })
            }
            placeholder="验收条件简述（分号分隔，可选）…"
            className="h-6 min-w-[180px] flex-1 rounded-[5px] px-2 text-[11.5px] outline-none"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-card)',
              color: 'var(--fg-primary)',
            }}
          />
        </div>
      )}

      <div className="optical-card composer-focus-ring mx-auto w-full max-w-[780px] rounded-[14px] transition-shadow">
        {/* Top Flush Dual-Layer Horizontal Context Window Bar */}
        <ContextWindowBar
          waterline={waterline}
          fallbackEstimatedTokens={fallbackEstimatedTokens}
          fallbackCachedPrefixTokens={fallbackCachedPrefixTokens}
          fallbackContextWindow={fallbackContextWindow}
          isStreaming={isStreaming}
          compacting={compacting}
          onOpenPromptBlocks={() => openInspectorTab('prompt')}
          onCompactSession={async (hint) => {
            await compactSession(hint);
          }}
        />

        {/* Pending Attachment Chips */}
        {pendingAttachments.length > 0 && (
          <div className="flex flex-wrap gap-1.5 px-3.5 pt-2.5">
            {pendingAttachments.map((att) => {
              const key = att.path ?? att.name ?? 'file';
              return (
                <span
                  key={key}
                  className="inline-flex h-[24px] items-center gap-1.5 rounded-full px-2.5 text-[11.5px]"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-secondary)',
                  }}
                >
                  <Paperclip size={11} style={{ color: 'var(--fg-muted)' }} />
                  <span className="max-w-[200px] truncate font-mono">{att.name ?? att.path}</span>
                  <button
                    type="button"
                    onClick={() => removePendingAttachment(key)}
                    className="rounded-full p-0.5 hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                    aria-label="移除附件"
                  >
                    <X size={11} />
                  </button>
                </span>
              );
            })}
          </div>
        )}

        {/* Multiline Input */}
        <div className="px-3.5 pt-2.5 pb-1">
          <textarea
            ref={textareaRef}
            rows={2}
            value={composerDraft}
            onChange={(e) => setComposerDraft(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={
              mode === 'plan'
                ? 'Plan 模式：输入需求，Agent 将先只读调研并提交可执行方案待你批准…'
                : mode === 'goal'
                  ? 'Goal 自治模式：描述目标与交付产物，Agent 将在三道熔断保护下自主推进…'
                  : '输入指令、检索工作区论文或提问…（Enter 发送，Shift+Enter 换行）'
            }
            className="rev-scroll max-h-[200px] w-full resize-none bg-transparent text-[14px] leading-[1.6] outline-none placeholder:text-[var(--fg-placeholder)]"
            style={{ color: 'var(--fg-primary)' }}
          />
        </div>

        {/* Bottom Control Bar (36px) */}
        <div className="flex h-[36px] items-center justify-between gap-2 px-3 pb-1.5">
          <div className="flex items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              onChange={(e) => void handleFileSelected(e)}
              className="hidden"
            />
            <button
              type="button"
              disabled={!projectId || uploading}
              onClick={() => fileInputRef.current?.click()}
              title="上传文件到项目工作区并附带到当前提问"
              className="flex h-7 items-center gap-1 rounded-[6px] px-2 text-[12px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-45"
              style={{ color: 'var(--fg-secondary)' }}
            >
              <Paperclip size={13} />
              <span>{uploading ? '上传中…' : '附件'}</span>
            </button>

            {supportsReasoning && (
              <div
                className="flex items-center rounded-full p-0.5 text-[11px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-1)',
                  border: '1px solid var(--border-subtle)',
                }}
              >
                <span className="px-2" style={{ color: 'var(--fg-muted)' }}>
                  推理
                </span>
                {EFFORT_OPTIONS.map((opt) => {
                  const active = reasoningEffort === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setReasoningEffort(opt.value)}
                      className="rounded-full px-2 py-0.5 font-medium transition-colors"
                      style={{
                        backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                        color: active ? 'var(--accent-iris-solid)' : 'var(--fg-muted)',
                      }}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            {!isStreaming && canRollback && (
              <button
                type="button"
                onClick={() => void rollbackLastTurn()}
                title="写入 turn/rolled_back 墓碑并把上轮提问回填输入框"
                className="flex h-7 items-center gap-1 rounded-[6px] px-2.5 text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <RotateCcw size={12} />
                <span>撤回上轮</span>
              </button>
            )}

            {isStreaming ? (
              <button
                type="button"
                onClick={() => void interruptActiveTurn()}
                title="协作式中断当前回合"
                className="flex h-7 items-center gap-1.5 rounded-[7px] px-3 text-[12px] font-medium text-white transition-opacity hover:opacity-90"
                style={{
                  backgroundColor: 'var(--accent-coral-solid)',
                  boxShadow: 'var(--bevel-specular)',
                }}
              >
                <Square size={11} fill="currentColor" />
                <span>停止</span>
              </button>
            ) : (
              <button
                type="button"
                disabled={!composerDraft.trim()}
                onClick={handleSend}
                className="flex h-7 items-center gap-1 rounded-[7px] px-3 text-[12px] font-medium text-white transition-opacity disabled:opacity-40"
                style={{
                  backgroundColor: 'var(--mode-accent)',
                  boxShadow: 'var(--bevel-specular)',
                }}
              >
                <ArrowUp size={13} />
                <span>发送</span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
