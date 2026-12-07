import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  ArrowUp,
  Check,
  ListChecks,
  Paperclip,
  Plus,
  ShieldAlert,
  ShieldCheck,
  Square,
  Target,
  X,
  Zap,
} from 'lucide-react';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ApprovalMode, ExecutionMode } from '@/types/api';
import type { CollaborationStatus, ContextWaterline } from '@/types/ui';
import { ModelSelectorPopover } from './ModelSelectorPopover';
import { StatusRingPopover } from './StatusRingPopover';

interface ComposerProps {
  projectId: string | null;
  waterline: ContextWaterline;
  collaborationStatus?: CollaborationStatus | null;
}

const COLLABORATION_LABELS: Record<CollaborationStatus, string> = {
  awaiting_input: '等待回答',
  awaiting_plan: '等待计划审批',
  awaiting_tool: '等待工具审批',
  drafting_plan: '正在拟定计划',
  executing_plan: '按已批计划执行',
  blocked: '执行受阻',
};

const APPROVAL_MODE_OPTIONS: Array<{
  id: ApprovalMode;
  shortLabel: string;
  label: string;
  desc: string;
  icon: typeof ShieldCheck;
  color: string;
}> = [
  {
    id: 'confirm_mutations',
    shortLabel: '需要确认',
    label: '需要确认',
    desc: '文件修改和需要执行权限的命令须经确认',
    icon: ShieldAlert,
    color: 'var(--accent-amber-solid)',
  },
  {
    id: 'auto_edit',
    shortLabel: '自动审批',
    label: '自动审批',
    desc: '自动放行文件编辑和常用只读、测试命令，其他执行操作须经确认',
    icon: ShieldCheck,
    color: 'var(--accent-cobalt-solid)',
  },
  {
    id: 'auto_all',
    shortLabel: '完全访问',
    label: '完全访问',
    desc: '自动放行文件编辑和沙箱允许的命令，安全规则继续生效',
    icon: Zap,
    color: 'var(--accent-emerald-solid)',
  },
];

const SLASH_COMMANDS: Array<{
  command: '/plan' | '/goal';
  mode: ExecutionMode;
  label: string;
  desc: string;
  icon: typeof ListChecks;
}> = [
  {
    command: '/plan',
    mode: 'plan',
    label: '计划模式',
    desc: '先只读调研并制定清晰方案，待你确认后执行',
    icon: ListChecks,
  },
  {
    command: '/goal',
    mode: 'goal',
    label: '目标模式',
    desc: '设定目标与步数上限，自主推进直至达成目标',
    icon: Target,
  },
];

/**
 * Floating Pure-White (Light) / Soft-Dark (Dark) Composer with ambient blue-violet-pink aura
 * strictly aligned with Reference Image 2:
 * - Bottom-left: circular "+" menu (upload, Goal mode, Plan mode) + Model Selector Pill
 * - Slash command autocomplete (/plan, /goal) + dismissible active mode chip (Standard hidden)
 * - Bottom-right: Circular Status Ring (○ X%) + pure-icon Send/Stop button
 */
export function Composer({ projectId, waterline, collaborationStatus }: ComposerProps) {
  const { mode, setMode, composerFocusNonce, showToast } = useUiStore();
  const { uploadFile } = useProjectStore();
  const {
    composerDraft,
    pendingAttachments,
    isStreaming,
    loadingSession,
    approvalMode,
    goalContract,
    setComposerDraft,
    addPendingAttachment,
    removePendingAttachment,
    setApprovalMode,
    setGoalContract,
    sendMessage,
    interruptActiveTurn,
  } = useSessionStore();

  const [uploading, setUploading] = useState(false);
  const [plusMenuOpen, setPlusMenuOpen] = useState(false);
  const [approvalMenuOpen, setApprovalMenuOpen] = useState(false);
  const [goalSettingsOpen, setGoalSettingsOpen] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const plusRef = useRef<HTMLDivElement | null>(null);
  const approvalRef = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    // Keep native editing independent of streamed React renders.
    if (el.value !== composerDraft) el.value = composerDraft;
    el.style.height = 'auto';
    el.style.height = `${Math.min(200, Math.max(48, el.scrollHeight))}px`;
  }, [composerDraft]);

  useEffect(() => {
    if (composerFocusNonce > 0) {
      textareaRef.current?.focus();
    }
  }, [composerFocusNonce]);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (plusRef.current && !plusRef.current.contains(e.target as Node)) {
        setPlusMenuOpen(false);
      }
      if (approvalRef.current && !approvalRef.current.contains(e.target as Node)) {
        setApprovalMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  // Slash command detection when input begins with /
  const slashQuery = composerDraft.startsWith('/') && !composerDraft.includes(' ')
    ? composerDraft.toLowerCase()
    : null;
  const matchedSlash = slashQuery && !loadingSession
    ? SLASH_COMMANDS.filter((c) => c.command.startsWith(slashQuery))
    : [];

  const applySlashCommand = (targetMode: ExecutionMode) => {
    setMode(targetMode);
    setComposerDraft('');
    textareaRef.current?.focus();
  };

  const handleSend = () => {
    if (isStreaming || loadingSession) return;
    const trimmed = composerDraft.trim();
    if (!trimmed) return;
    if (trimmed === '/plan') {
      applySlashCommand('plan');
      return;
    }
    if (trimmed === '/goal') {
      applySlashCommand('goal');
      return;
    }
    void sendMessage(trimmed, { projectId });
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      if (matchedSlash.length === 1 && slashQuery && slashQuery !== '/') {
        e.preventDefault();
        applySlashCommand(matchedSlash[0]!.mode);
        return;
      }
      e.preventDefault();
      handleSend();
    } else if (e.key === 'Escape') {
      setPlusMenuOpen(false);
    }
  };

  const handleFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !projectId) {
      if (!projectId) showToast('请先进入或选择一个项目', 'info');
      return;
    }
    setUploading(true);
    try {
      const uploaded = await uploadFile(projectId, file);
      addPendingAttachment({
        name: file.name,
        path: uploaded.path,
        size_bytes: uploaded.size_bytes,
      });
      showToast(`已附加文件：${file.name}`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '文件上传失败', 'error');
    } finally {
      setUploading(false);
    }
  };

  const hasText = composerDraft.trim().length > 0;
  const activeApprovalOpt =
    APPROVAL_MODE_OPTIONS.find((o) => o.id === approvalMode) ?? APPROVAL_MODE_OPTIONS[1]!;
  const ActiveApprovalIcon = activeApprovalOpt.icon;

  return (
    <div
      data-testid="composer-aura-root"
      data-streaming={isStreaming ? 'true' : 'false'}
      className="rev-composer-aura shrink-0 px-4 pb-5 pt-2"
    >
      <div className="rev-ambient-glow" aria-hidden="true" />
      <div className="relative mx-auto w-full max-w-[760px]">
        {/* Slash Command Autocomplete Popover */}
        {matchedSlash.length > 0 && (
          <div
            data-testid="slash-command-popover"
            className="optical-popover absolute bottom-full left-0 z-40 mb-2 w-[300px] rounded-[14px] p-1.5"
          >
            {matchedSlash.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.command}
                  type="button"
                  onClick={() => applySlashCommand(item.mode)}
                  className="flex w-full items-start gap-2.5 rounded-[10px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                >
                  <Icon
                    size={15}
                    className="mt-0.5 shrink-0"
                    style={{
                      color:
                        item.mode === 'goal'
                          ? 'var(--accent-amber-solid)'
                          : 'var(--accent-iris-solid)',
                    }}
                  />
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 text-[13px] font-medium">
                      <span className="font-mono">{item.command}</span>
                      <span style={{ color: 'var(--fg-secondary)' }}>{item.label}</span>
                    </div>
                    <div className="text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                      {item.desc}
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}

        {/* Optional lightweight Goal parameters row when Goal mode is active & expanded */}
        {mode === 'goal' && goalSettingsOpen && (
          <div
            data-testid="goal-contract-bar"
            className="optical-popover mb-2 flex flex-wrap items-center gap-3 rounded-[14px] px-3.5 py-2 text-[12px]"
          >
            <span
              className="flex items-center gap-1 font-medium"
              style={{ color: 'var(--accent-amber-solid)' }}
            >
              <Target size={13} />
              <span>目标参数</span>
            </span>
            <label className="flex items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
              <span>最大步数</span>
              <input
                type="number"
                min={1}
                placeholder="无限制"
                value={goalContract.max_steps ?? ''}
                onChange={(e) => {
                  const trimmed = e.target.value.trim();
                  setGoalContract({
                    max_steps: trimmed
                      ? Math.max(1, Number.parseInt(trimmed, 10) || 1)
                      : null,
                  });
                }}
                className="tabular-nums h-6 w-16 rounded-[6px] px-1.5 text-right text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-subtle)' }}
              />
            </label>
            <label className="flex items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
              <span>预算上限($)</span>
              <input
                type="number"
                min={0.05}
                step={0.1}
                placeholder="无限制"
                value={goalContract.max_cost_usd ?? ''}
                onChange={(e) => {
                  const trimmed = e.target.value.trim();
                  setGoalContract({
                    max_cost_usd: trimmed
                      ? Math.max(0.05, Number.parseFloat(trimmed) || 0.05)
                      : null,
                  });
                }}
                className="tabular-nums h-6 w-16 rounded-[6px] px-1.5 text-right text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-subtle)' }}
              />
            </label>
            <button
              type="button"
              onClick={() => setGoalSettingsOpen(false)}
              className="ml-auto rounded p-0.5 hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
              aria-label="收起目标参数"
            >
              <X size={13} />
            </button>
          </div>
        )}

        {/* Main Floating Composer Card */}
        <div className="rev-composer-card rounded-[20px]">
          {/* Active Mode Micro-Chip (Standard is hidden by default) + Attachments */}
          {(mode !== 'standard' || collaborationStatus || pendingAttachments.length > 0) && (
            <div className="flex flex-wrap items-center gap-1.5 px-4 pt-3">
              {collaborationStatus && (
                <span
                  role="status"
                  data-collaboration-status={collaborationStatus}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-subtle)] px-2.5 py-0.5 text-[12px] text-[var(--fg-secondary)]"
                >
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full"
                    style={{
                      backgroundColor: collaborationStatus === 'blocked'
                        ? 'var(--accent-coral-solid)'
                        : collaborationStatus === 'executing_plan' || collaborationStatus === 'drafting_plan'
                          ? 'var(--accent-iris-solid)'
                          : 'var(--accent-amber-solid)',
                    }}
                  />
                  {COLLABORATION_LABELS[collaborationStatus]}
                </span>
              )}
              {mode === 'plan' && (
                <span
                  data-testid="active-mode-chip"
                  className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[12px] font-medium"
                  style={{
                    backgroundColor: 'var(--accent-iris-soft)',
                    color: 'var(--fg-iris)',
                  }}
                >
                  <ListChecks size={13} />
                  <span>计划模式</span>
                  <button
                    type="button"
                    onClick={() => setMode('standard')}
                    className="rounded-full p-0.5 hover:bg-black/10"
                    aria-label="退出计划模式"
                  >
                    <X size={11} />
                  </button>
                </span>
              )}

              {mode === 'goal' && (
                <span
                  data-testid="active-mode-chip"
                  className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[12px] font-medium"
                  style={{
                    backgroundColor: 'var(--accent-amber-soft)',
                    color: 'var(--fg-amber)',
                  }}
                >
                  <Target size={13} />
                  <button
                    type="button"
                    onClick={() => setGoalSettingsOpen((v) => !v)}
                    className="hover:underline"
                    title="点击调整步数与预算上限"
                  >
                    目标模式 · {goalContract.max_steps != null ? `${goalContract.max_steps} 步` : '无限制步数'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMode('standard');
                      setGoalSettingsOpen(false);
                    }}
                    className="rounded-full p-0.5 hover:bg-black/10"
                    aria-label="退出目标模式"
                  >
                    <X size={11} />
                  </button>
                </span>
              )}

              {pendingAttachments.map((att, idx) => {
                const key = att.path ?? att.name ?? String(idx);
                return (
                  <span
                    key={key}
                    className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[12px]"
                    style={{
                      backgroundColor: 'var(--bg-subtle)',
                      color: 'var(--fg-secondary)',
                    }}
                  >
                    <Paperclip size={11} style={{ color: 'var(--fg-muted)' }} />
                    <span className="max-w-[180px] truncate">{att.name ?? att.path}</span>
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

          {/* Textarea */}
          <div className="px-4 pb-1 pt-3.5">
            <textarea
              ref={textareaRef}
              rows={2}
              defaultValue={composerDraft}
              onInput={(e) => setComposerDraft(e.currentTarget.value)}
              onKeyDown={handleKeyDown}
              placeholder="描述任务或提出问题...（Enter 发送，Shift + Enter 换行）"
              className="rev-scroll max-h-[200px] w-full resize-none bg-transparent text-[14.5px] leading-[1.6] outline-none placeholder:text-[var(--fg-placeholder)]"
              style={{ color: 'var(--fg-primary)' }}
            />
          </div>

          {/* Bottom Control Row */}
          <div className="flex items-center justify-between gap-2 px-3.5 pb-3 pt-1">
            {/* Left: Circular "+" Button + Model Selector Pill */}
            <div className="flex min-w-0 items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                onChange={(e) => void handleFileSelected(e)}
                className="hidden"
              />

              <div ref={plusRef} className="relative">
                <button
                  type="button"
                  data-testid="composer-plus-btn"
                  disabled={loadingSession}
                  onClick={() => setPlusMenuOpen((v) => !v)}
                  title="附件与模式"
                  className="rev-composer-plus-btn flex h-[32px] w-[32px] items-center justify-center rounded-full"
                  style={
                    plusMenuOpen
                      ? {
                          backgroundColor: 'var(--pill-bg-hover)',
                          borderColor: 'var(--accent-cobalt-border)',
                          color: 'var(--fg-primary)',
                        }
                      : undefined
                  }
                  aria-label="更多输入操作"
                >
                  <Plus size={15} strokeWidth={1.8} />
                </button>

                {plusMenuOpen && (
                  <div
                    data-testid="composer-plus-menu"
                    className="optical-popover absolute bottom-10 left-0 z-40 w-[184px] rounded-[14px] p-1.5 text-[13px]"
                  >
                    <button
                      type="button"
                      disabled={uploading}
                      onClick={() => {
                        setPlusMenuOpen(false);
                        fileInputRef.current?.click();
                      }}
                      className="flex w-full items-center gap-2.5 rounded-[9px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
                    >
                      <Paperclip size={15} strokeWidth={1.75} style={{ color: 'var(--fg-secondary)' }} />
                      <span>{uploading ? '上传中…' : '上传附件'}</span>
                    </button>

                    <button
                      type="button"
                      data-testid="menu-goal-mode-btn"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        setMode(mode === 'goal' ? 'standard' : 'goal');
                      }}
                      className="flex w-full items-center gap-2.5 rounded-[9px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                    >
                      <Target
                        size={15}
                        strokeWidth={1.75}
                        style={{
                          color:
                            mode === 'goal'
                              ? 'var(--accent-amber-solid)'
                              : 'var(--fg-secondary)',
                        }}
                      />
                      <span>目标模式</span>
                    </button>

                    <button
                      type="button"
                      data-testid="menu-plan-mode-btn"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        setMode(mode === 'plan' ? 'standard' : 'plan');
                      }}
                      className="flex w-full items-center gap-2.5 rounded-[9px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                    >
                      <ListChecks
                        size={15}
                        strokeWidth={1.75}
                        style={{
                          color:
                            mode === 'plan'
                              ? 'var(--accent-iris-solid)'
                              : 'var(--fg-secondary)',
                        }}
                      />
                      <span>计划模式</span>
                    </button>
                  </div>
                )}
              </div>

              <ModelSelectorPopover />
            </div>

            {/* Right: 3-tier Approval Switcher + Circular Status Ring (○ X%) + Send / Stop */}
            <div className="flex shrink-0 items-center gap-1.5">
              {/* Approval Mode Switcher (USR-04: directly left of StatusRingPopover) */}
              <div ref={approvalRef} className="relative">
                <button
                  type="button"
                  data-testid="approval-mode-switcher"
                  data-approval-mode={approvalMode}
                  onClick={() => setApprovalMenuOpen((v) => !v)}
                  title={`当前审批策略：${activeApprovalOpt.label}（点击切换）`}
                  className="flex h-[30px] items-center gap-1 rounded-full px-2.5 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
                  style={{
                    color: 'var(--fg-secondary)',
                    backgroundColor: approvalMenuOpen ? 'var(--hover-wash)' : 'transparent',
                  }}
                >
                  <ActiveApprovalIcon size={13} style={{ color: activeApprovalOpt.color }} />
                  <span className="hidden sm:inline">{activeApprovalOpt.shortLabel}</span>
                </button>

                {approvalMenuOpen && (
                  <div
                    data-testid="approval-mode-popover"
                    className="optical-popover absolute bottom-10 right-0 z-40 w-[248px] rounded-[14px] p-1.5 text-[12.5px]"
                    style={{ backgroundColor: 'var(--bg-elevated)' }}
                  >
                    <div
                      className="px-2.5 py-1 text-[11px] font-medium"
                      style={{ color: 'var(--fg-muted)' }}
                    >
                      工具审批策略
                    </div>
                    {APPROVAL_MODE_OPTIONS.map((opt) => {
                      const Icon = opt.icon;
                      const selected = approvalMode === opt.id;
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          data-testid={`approval-option-${opt.id}`}
                          onClick={() => {
                            setApprovalMode(opt.id);
                            setApprovalMenuOpen(false);
                          }}
                          className="flex w-full items-start gap-2.5 rounded-[10px] px-2.5 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
                          style={{
                            backgroundColor: selected ? 'var(--bg-active)' : 'transparent',
                          }}
                        >
                          <Icon size={14} className="mt-0.5 shrink-0" style={{ color: opt.color }} />
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center justify-between gap-2">
                              <span
                                className="font-medium"
                                style={{ color: 'var(--fg-primary)' }}
                              >
                                {opt.label}
                              </span>
                              {selected && (
                                <Check size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />
                              )}
                            </div>
                            <div
                              className="mt-0.5 text-[11px] leading-snug"
                              style={{ color: 'var(--fg-muted)' }}
                            >
                              {opt.desc}
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <StatusRingPopover waterline={waterline} />

              {isStreaming ? (
                <button
                  type="button"
                  data-testid="composer-stop-btn"
                  onClick={() => void interruptActiveTurn()}
                  title="停止生成"
                  aria-label="停止生成"
                  className="flex h-[36px] w-[36px] items-center justify-center rounded-[11px] text-white transition-transform hover:scale-[1.02]"
                  style={{ backgroundColor: 'var(--fg-primary)' }}
                >
                  <Square
                    size={13}
                    fill="currentColor"
                    style={{ color: 'var(--bg-canvas)' }}
                  />
                </button>
              ) : (
                <button
                  type="button"
                  data-testid="composer-send-btn"
                  disabled={!hasText || loadingSession}
                  onClick={handleSend}
                  title="发送"
                  aria-label="发送"
                  className="flex h-[36px] w-[36px] items-center justify-center rounded-[11px] transition-all"
                  style={{
                    backgroundColor: hasText && !loadingSession
                      ? 'var(--accent-cobalt-solid)'
                      : 'var(--send-disabled-bg)',
                    color: hasText && !loadingSession ? '#FFFFFF' : 'var(--send-disabled-fg)',
                  }}
                >
                  <ArrowUp size={17} strokeWidth={2.2} />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
