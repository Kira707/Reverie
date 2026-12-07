import { Fragment, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  Copy,
  FileDiff,
  History,
  Loader2,
  PauseCircle,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
} from 'lucide-react';
import { formatRelativeTime } from '@/core/formatTime';
import { sharedStreamFeather } from '@/core/streamFeather';
import type { GoalProgressOut, ProjectOut, ResolveInteractionRequest } from '@/types/api';
import type { RagCitation } from '@/types/events';
import type { CompactionDividerItem, GoalCompletionReport, RenderTurn, StreamItem, TurnFileChange } from '@/types/ui';
import { AskUserCard } from './AskUserCard';
import { GoalBanner } from './GoalBanner';
import { HitlApprovalCard } from './HitlApprovalCard';
import { MessageFeedback } from './MessageFeedback';
import { NavigatorRail } from './NavigatorRail';
import { PlanCard } from './PlanCard';
import { ReasoningBlock } from './ReasoningBlock';
import { SafeMarkdown } from './SafeMarkdown';
import { TodoTimelineCard } from './TodoTimelineCard';
import { ToolCallCard } from './ToolCallCard';
import { UserBubble } from './UserBubble';
import { WelcomeView } from './WelcomeView';

const STICKY_BOTTOM_THRESHOLD_PX = 32;
const READING_BLOCKS = '.rev-markdown > *, [data-testid="tool-call-card"], [data-testid="hitl-approval-card"]';

type ReadingAnchor = { turnSeq: string; block: number; offset: number };

function readAnchor(viewport: HTMLDivElement): ReadingAnchor | null {
  const edge = viewport.getBoundingClientRect().top;
  const turn = [...viewport.querySelectorAll<HTMLElement>('[data-turn-seq]')].find(
    (node) => node.getBoundingClientRect().bottom > edge,
  );
  if (!turn?.dataset.turnSeq) return null;
  const blocks = [...turn.querySelectorAll<HTMLElement>(READING_BLOCKS)];
  const block = blocks.findIndex((node) => node.getBoundingClientRect().bottom > edge);
  const target = blocks[block] ?? turn;
  return { turnSeq: turn.dataset.turnSeq, block, offset: target.getBoundingClientRect().top - edge };
}
const MAX_RENDERED_TURNS = 60;
const MAX_RENDERED_CARDS = 120;

const MODE_LABEL: Record<string, string> = {
  standard: '标准模式',
  plan: '计划模式',
  goal: '目标模式',
};

interface MessageStreamProps {
  passiveMemoryCard?: React.ReactNode;
  project: ProjectOut | null;
  hasActiveSession: boolean;
  sessionId?: string | null;
  streamItems: StreamItem[];
  citationsByChunkId: Record<string, RagCitation>;
  activeGoalProgress: GoalProgressOut | null;
  activeTaskTurn: RenderTurn | null;
  primaryPendingApprovalId: string | null;
  isStreaming: boolean;
  reconnectingAttempt: number;
  loadingSession: boolean;
  eventsHasMore: boolean;
  loadingOlderEvents: boolean;
  streamError: string | null;
  onLoadOlderEvents: () => void;
  onQuickPrompt: (prompt: string) => void;
  onForkAtSeq: (atSeq: number) => void;
  onSubmitApproval: (
    callId: string,
    approved: boolean,
    reason?: string,
    suspensionId?: string | null,
  ) => void;
  onResolveInteraction?: (suspensionId: string, payload: ResolveInteractionRequest) => void;
  onPlanRequestModify: (callId: string, feedback: string, suspensionId?: string | null) => void;
  onOpenSubagentSession: (childSessionId: string) => void;
  onOpenFilePreview: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}

const GOAL_REPORT_BADGE: Record<
  GoalCompletionReport['reportStatus'],
  { label: string; color: string; bg: string }
> = {
  reported: {
    label: '目标已达成',
    color: 'var(--accent-emerald-solid)',
    bg: 'var(--accent-emerald-soft)',
  },
  fallback: {
    label: '自动汇总报告',
    color: 'var(--accent-cobalt-solid)',
    bg: 'var(--accent-cobalt-soft)',
  },
  truncated: {
    label: '报告已截断',
    color: 'var(--accent-amber-solid)',
    bg: 'var(--accent-amber-soft)',
  },
  incomplete: {
    label: '未完全达成',
    color: 'var(--accent-amber-solid)',
    bg: 'var(--accent-amber-soft)',
  },
  pending: {
    label: '正在整理报告',
    color: 'var(--fg-muted)',
    bg: 'var(--bg-subtle)',
  },
};

function GoalCompletionCard({ report }: { report: GoalCompletionReport }) {
  const badge = GOAL_REPORT_BADGE[report.reportStatus] ?? GOAL_REPORT_BADGE.reported;
  return (
    <div
      data-testid="goal-completion-card"
      data-report-status={report.reportStatus}
      className="my-2 overflow-hidden rounded-[14px]"
      style={{
        backgroundColor: 'var(--bg-surface)',
        border: '1px solid var(--border-subtle)',
        boxShadow: 'var(--shadow-card)',
      }}
    >
      <div
        className="flex items-center justify-between gap-2 px-4 py-2.5"
        style={{
          backgroundColor: badge.bg,
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <span
          className="flex items-center gap-1.5 text-[12.5px] font-medium"
          style={{ color: badge.color }}
        >
          <CheckCircle2 size={14} />
          <span>Goal 执行完成总结</span>
        </span>
        <span
          className="rounded-full px-2 py-0.5 text-[11px] font-medium"
          style={{
            backgroundColor: 'var(--bg-surface)',
            color: badge.color,
          }}
        >
          {badge.label}
        </span>
      </div>

      <div className="space-y-3 px-4 py-3 text-[13.5px]">
        {report.summary && <SafeMarkdown content={report.summary} />}

        {report.evidence.length > 0 && (
          <div
            className="rounded-[10px] px-3 py-2.5"
            style={{ backgroundColor: 'var(--bg-rail)' }}
          >
            <div
              className="mb-1.5 text-[11.5px] font-medium"
              style={{ color: 'var(--fg-muted)' }}
            >
              关键证据与核验项
            </div>
            <ul className="list-disc space-y-1 pl-4 text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
              {report.evidence.map((item, idx) => (
                <li key={idx} className="break-words">
                  {typeof item === 'string' ? item : (
                    <>{item.observation} <span className="tabular-nums text-[var(--fg-muted)]">
                      {item.tool_name && `· ${item.tool_name} `}· 事件 #{item.event_seq}
                    </span></>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

function CompactionDivider({ item }: { item: CompactionDividerItem }) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div data-testid="compaction-divider" className="my-5">
      <div className="flex items-center gap-3">
        <div className="h-px flex-1" style={{ backgroundColor: 'var(--border-subtle)' }} />
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-muted)' }}
        >
          {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          <span>{item.tier === 'l2' || (!item.tier && item.summary) ? '压缩交接检查点' : '历史工具输出已折叠'}</span>
          {item.prunedCount > 0 && (
            <span className="tabular-nums">· 精简 {item.prunedCount} 项中间输出</span>
          )}
        </button>
        <div className="h-px flex-1" style={{ backgroundColor: 'var(--border-subtle)' }} />
      </div>

      {expanded && (
        <div
          className="mt-2.5 rounded-[12px] px-4 py-3 text-[12.5px] leading-[1.65]"
          style={{
            backgroundColor: 'var(--bg-subtle)',
            color: 'var(--fg-secondary)',
          }}
        >
          {item.summary && item.tier !== 'l1'
            ? <SafeMarkdown content={item.summary} />
            : <p>历史工具输出保留了重读路标，可在原工具卡查看结果。</p>}
        </div>
      )}
    </div>
  );
}

function StreamingFeatherMarkdown({
  content,
  isStreaming,
  citationsByChunkId,
  onJumpToCitation,
}: {
  content: string;
  isStreaming: boolean;
  citationsByChunkId: Record<string, RagCitation>;
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const prevLenRef = useRef(content.length);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const prevLen = prevLenRef.current;
    prevLenRef.current = content.length;
    if (isStreaming && content.length > prevLen) {
      sharedStreamFeather.pushTrailingDelta(el, content.length - prevLen);
    }
  }, [content, isStreaming]);

  useEffect(() => {
    if (!isStreaming) {
      sharedStreamFeather.clear();
    }
    return () => {
      sharedStreamFeather.clear();
    };
  }, [isStreaming]);

  return (
    <div ref={containerRef}>
      <SafeMarkdown
        content={content}
        citationsByChunkId={citationsByChunkId}
        onJumpToCitation={onJumpToCitation}
      />
    </div>
  );
}

function FileChangeCounts({ added, removed }: Pick<TurnFileChange, 'added' | 'removed'>) {
  return (
    <span className="flex shrink-0 gap-1.5 tabular-nums" aria-label={`新增 ${added} 行，删除 ${removed} 行`}>
      <span className="text-[var(--accent-emerald-solid)]">+{added}</span>
      <span className="text-[var(--accent-coral-solid)]">-{removed}</span>
    </span>
  );
}

function TurnFileChanges({
  changes,
  onOpenFilePreview,
}: {
  changes: TurnFileChange[];
  onOpenFilePreview?: TurnViewProps['onOpenFilePreview'];
}) {
  const [expanded, setExpanded] = useState(false);
  const panelId = useId();
  const totals = changes.reduce((sum, change) => ({
    added: sum.added + change.added,
    removed: sum.removed + change.removed,
  }), { added: 0, removed: 0 });

  return (
    <div data-testid="turn-file-changes" className="text-[12px] text-[var(--fg-secondary)]">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={panelId}
        onClick={() => setExpanded((value) => !value)}
        className="inline-flex max-w-full items-center gap-2 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2.5 py-1 transition-[background-color,transform] duration-150 hover:bg-[var(--hover-wash)] focus-visible:outline focus-visible:outline-[var(--accent-cobalt-solid)] motion-safe:active:scale-[0.98] motion-reduce:transition-none"
        style={{ boxShadow: 'var(--bevel-specular)' }}
      >
        <FileDiff size={14} aria-hidden="true" className="shrink-0 text-[var(--fg-muted)]" />
        <span>{changes.length} 个文件已修改</span>
        <FileChangeCounts {...totals} />
        <ChevronDown
          size={13}
          aria-hidden="true"
          className={`shrink-0 text-[var(--fg-muted)] transition-transform duration-150 ease-[var(--ease-out-clean)] motion-reduce:transition-none ${expanded ? 'rotate-180' : ''}`}
        />
      </button>
      <div
        id={panelId}
        inert={!expanded}
        className={`grid transition-[grid-template-rows,opacity] duration-150 ease-[var(--ease-out-clean)] motion-reduce:transition-none ${expanded ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0'}`}
      >
        <div className="min-h-0 overflow-hidden">
          <ul className="mt-1.5">
            {changes.map(({ path, status, added, removed }) => (
              <li key={path} className="flex items-center gap-2.5 border-b border-[var(--border-subtle)] px-2 py-1 last:border-b-0">
                {onOpenFilePreview ? (
                  <button
                    type="button"
                    title={path}
                    onClick={() => onOpenFilePreview(path)}
                    className="min-w-0 flex-1 truncate rounded-[var(--r-sm)] px-1.5 py-1 text-left font-mono hover:bg-[var(--hover-wash)] focus-visible:outline focus-visible:outline-[var(--accent-cobalt-solid)]"
                  >
                    {path}
                  </button>
                ) : <span title={path} className="min-w-0 flex-1 truncate px-1.5 font-mono">{path}</span>}
                <span className="shrink-0 rounded-[var(--r-xs)] bg-[var(--bg-subtle)] px-1.5 text-[11.5px] text-[var(--fg-muted)]">
                  {status === 'created' ? '新建' : '修改'}
                </span>
                <FileChangeCounts added={added} removed={removed} />
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

export interface TurnViewProps {
  sessionId?: string | null;
  turn: RenderTurn;
  isLastUserMessage?: boolean;
  isMonitored?: boolean;
  citationsByChunkId: Record<string, RagCitation>;
  primaryPendingApprovalId?: string | null;
  isStreaming?: boolean;
  readOnly?: boolean;
  highlighted?: boolean;
  isPulsing?: boolean;
  onForkAtSeq?: (atSeq: number) => void;
  onSubmitApproval?: (
    callId: string,
    approved: boolean,
    reason?: string,
    suspensionId?: string | null,
  ) => void;
  onResolveInteraction?: (suspensionId: string, payload: ResolveInteractionRequest) => void;
  onPlanRequestModify?: (callId: string, feedback: string, suspensionId?: string | null) => void;
  onOpenSubagentSession?: (childSessionId: string) => void;
  onOpenFilePreview?: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}

export function TurnView({
  turn,
  sessionId,
  isLastUserMessage = false,
  isMonitored = false,
  citationsByChunkId,
  primaryPendingApprovalId = null,
  isStreaming = false,
  readOnly = false,
  highlighted = false,
  isPulsing = false,
  onSubmitApproval,
  onResolveInteraction,
  onPlanRequestModify,
  onOpenSubagentSession,
  onOpenFilePreview,
}: TurnViewProps) {
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [feedbackByStep, setFeedbackByStep] = useState<Record<string, 'up' | 'down' | null>>({});

  const handleCopy = async (text: string, key: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(key);
      setTimeout(() => setCopiedId(null), 1500);
    } catch {
      // Ignore clipboard failures
    }
  };

  return (
    <article
      data-turn-seq={turn.userSeq}
      className={`space-y-4 transition-colors ${highlighted || isPulsing ? 'rev-turn-pulse' : ''}`}
    >
      {/* User Message Bubble (Right-aligned, pure white + soft shadow) */}
      {(turn.userContent.trim().length > 0 || turn.userAttachments.length > 0) && (
        <UserBubble
          content={turn.userContent}
          attachments={turn.userAttachments}
          timeMs={turn.userTimeMs}
          isLastUserMessage={isLastUserMessage && !readOnly}
          isSynthetic={turn.isSynthetic}
        />
      )}

      {/* Passive / Active Mode Change Subtle Notices */}
      {turn.modeChanges.map((mc) => (
        <div
          key={`mode-${mc.seq}`}
          data-testid="mode-changed-notice"
          className="flex items-center gap-2 py-0.5 text-[12px]"
          style={{ color: 'var(--fg-muted)' }}
        >
          <Sparkles size={12} style={{ color: 'var(--accent-iris-solid)' }} />
          <span>
            {mc.trigger === 'agent' ? '助手自动切换至' : '已切换至'}{' '}
            <strong className="font-medium" style={{ color: 'var(--fg-secondary)' }}>
              {MODE_LABEL[mc.toMode] ?? mc.toMode}
            </strong>
            {mc.reason ? ` · ${mc.reason}` : ''}
          </span>
        </div>
      ))}

      {/* Subtle Context Injection Notices (borderless) */}
      {turn.injections.filter((inj) => inj.source !== 'mode' && inj.source !== 'goal').map((inj) => (
        <div
          key={inj.seq}
          className="flex items-center gap-1.5 py-0.5 text-[12px]"
          style={{ color: 'var(--fg-muted)' }}
        >
          <span>{inj.key === 'standard_write_verification'
            ? '已提醒助手核验本轮改动'
            : `已加载上下文：${inj.key || inj.source}`}</span>
        </div>
      ))}

      {/* Assistant Steps — borderless direct canvas typography (Reference Image 2) */}
      <div className="space-y-3">
        {turn.steps.map((step, stepIdx) => {
          const hasText = step.content.trim().length > 0;
          const isFinalTextStep =
            hasText && !step.contentStreaming && !turn.isRunning && stepIdx === turn.steps.length - 1;
          const fb = feedbackByStep[step.id] ?? null;

          return (
            <div key={step.id} className="space-y-2">
              <ReasoningBlock
                reasoning={step.reasoning}
                isStreaming={step.reasoningStreaming}
                hasContentStarted={hasText || step.toolCalls.length > 0}
                durationMs={step.reasoningDurationMs}
              />

              {step.toolCalls.length > 0 && (
                <div className="space-y-1">
                  {step.toolCalls.map((tc, index) => {
                    const wave = tc.readWave;
                    if (wave && step.toolCalls[index - 1]?.readWave?.key !== wave.key) {
                      const batch = step.toolCalls.filter((item) => item.readWave?.key === wave.key);
                      const completed = batch.filter((item) => item.subagentStatus || item.status !== 'running').length;
                      return (
                        <Fragment key={tc.id}>
                          {turn.isRunning && completed < wave.size && (
                            <div role="status" className="flex items-center gap-1.5 px-2 py-0.5 text-[11.5px]"
                              style={{ color: 'var(--fg-secondary)' }}>
                              <Loader2 size={12} className="animate-rev-spin" aria-hidden="true" />
                              {wave.delegated ? '正在并行探索' : '并行读取'}
                              <span className="tabular-nums">{completed}/{wave.size}{wave.delegated ? ' 完成' : ''}</span>
                            </div>
                          )}
                          <ToolCallCard item={tc} onOpenFilePreview={onOpenFilePreview}
                            onOpenSubagentSession={onOpenSubagentSession} />
                        </Fragment>
                      );
                    }
                    if (tc.name === 'submit_plan' && tc.planProposal) {
                      return (
                        <PlanCard
                          key={tc.id}
                          item={tc}
                          submitting={isStreaming}
                          onApprove={readOnly || !onSubmitApproval ? undefined :
                            (id) => onSubmitApproval(id, true, '', tc.suspensionId)}
                          onRequestModify={readOnly || !onPlanRequestModify ? undefined :
                            (id, fb) => onPlanRequestModify(id, fb, tc.suspensionId)}
                        />
                      );
                    }
                    if (tc.status === 'awaiting_approval' && !readOnly && onSubmitApproval) {
                      return (
                        <HitlApprovalCard
                          key={tc.id}
                          item={tc}
                          isPrimaryPending={primaryPendingApprovalId === tc.id}
                          submitting={isStreaming}
                          onApprove={(id) => onSubmitApproval(id, true, '', tc.suspensionId)}
                          onDeny={(id, reason) =>
                            onSubmitApproval(id, false, reason, tc.suspensionId)
                          }
                        />
                      );
                    }
                    return (
                      <ToolCallCard
                        key={tc.id}
                        item={tc}
                        onSubmitApproval={onSubmitApproval}
                        onOpenSubagentSession={onOpenSubagentSession}
                        onOpenFilePreview={onOpenFilePreview}
                      />
                    );
                  })}
                </div>
              )}

              {hasText && (
                <div>
                  <StreamingFeatherMarkdown
                    content={step.content}
                    isStreaming={step.contentStreaming}
                    citationsByChunkId={citationsByChunkId}
                    onJumpToCitation={onOpenFilePreview}
                  />

                  {/* Minimal AI Action Bar: Copy, Thumbs Up, Thumbs Down & Relative Time (Reference Image 2) */}
                  {isFinalTextStep && !readOnly && (
                    <div
                      data-testid="ai-action-bar"
                      className="mt-2.5 flex items-center gap-1 text-[12px]"
                      style={{ color: 'var(--fg-muted)' }}
                    >
                      <button
                        type="button"
                        onClick={() => void handleCopy(step.content, step.id)}
                        title="复制回复"
                        className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
                        style={{ color: 'var(--fg-muted)' }}
                        aria-label="复制回复"
                      >
                        {copiedId === step.id ? (
                          <Check size={14} style={{ color: 'var(--accent-emerald-solid)' }} />
                        ) : (
                          <Copy size={14} strokeWidth={1.7} />
                        )}
                      </button>

                      <button
                        type="button"
                        onClick={() =>
                          setFeedbackByStep((prev) => ({
                            ...prev,
                            [step.id]: prev[step.id] === 'up' ? null : 'up',
                          }))
                        }
                        title="赞同"
                        className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
                        style={{
                          color:
                            fb === 'up' ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
                        }}
                        aria-label="点赞"
                      >
                        <ThumbsUp size={14} strokeWidth={1.7} />
                      </button>

                      <button
                        type="button"
                        onClick={() =>
                          setFeedbackByStep((prev) => ({
                            ...prev,
                            [step.id]: prev[step.id] === 'down' ? null : 'down',
                          }))
                        }
                        title="改进建议"
                        className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
                        style={{
                          color:
                            fb === 'down' ? 'var(--accent-coral-solid)' : 'var(--fg-muted)',
                        }}
                        aria-label="点踩"
                      >
                        <ThumbsDown size={14} strokeWidth={1.7} />
                      </button>

                      {sessionId && turn.turnId && step.assistantMessageSeq !== null && !step.assistantUsedTools && (
                        <MessageFeedback sessionId={sessionId} turnId={turn.turnId} headSeq={step.assistantMessageSeq} />
                      )}
                      <span className="tabular-nums ml-1.5 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                        {formatRelativeTime(turn.userTimeMs, true)}
                      </span>
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}

        {turn.fileChanges.length > 0 && (
          <TurnFileChanges changes={turn.fileChanges} onOpenFilePreview={onOpenFilePreview} />
        )}

        {/* Structured Ask-User Question Cards (interaction/question) */}
        {turn.questionItems.map((qItem) => (
          <AskUserCard
            key={qItem.suspensionId}
            item={qItem}
            submitting={isStreaming || readOnly}
            onResolve={(suspId, payload) => onResolveInteraction?.(suspId, payload)}
          />
        ))}

        {turn.todos.length > 0 && (
          <TodoTimelineCard
            todos={turn.todos}
            mode={turn.mode}
            interrupted={turn.interrupts.length > 0 || turn.outcome === 'interrupted' || turn.stopReason === 'interrupted'}
          />
        )}
        {turn.goalProgress && !isMonitored && (
          <details data-testid="turn-goal-summary" className="group overflow-hidden rounded-[12px] border border-[var(--border-card)] bg-[var(--bg-tonal-3)] shadow-[var(--bevel-specular)]">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 rounded-[11px] px-3 py-2 text-[13px] text-[var(--fg-primary)] hover:bg-[var(--hover-wash)] [&::-webkit-details-marker]:hidden">
              <span>Goal 运行指标</span>
              <ChevronDown size={14} aria-hidden="true" className="text-[var(--fg-muted)] transition-transform group-open:rotate-180 motion-reduce:transition-none" />
            </summary>
            <GoalBanner progress={turn.goalProgress} isRunning={false} turnSummary />
          </details>
        )}

        {/* Structured Goal Completion Report Card (USR-17) */}
        {turn.goalCompletion && <GoalCompletionCard report={turn.goalCompletion} />}

        {/* Output Truncation Gentle Badge */}
        {turn.truncated && !turn.isRunning && (
          <div
            data-testid="turn-truncated-badge"
            className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px]"
            style={{
              backgroundColor: 'var(--accent-amber-soft)',
              color: 'var(--fg-amber)',
            }}
          >
            <AlertTriangle size={12} />
            <span>输出达到长度上限已截断，可发送「继续」补全剩余内容</span>
          </div>
        )}

        {/* Running Indicator */}
        {turn.isRunning && (
          <div className="flex items-center gap-2 py-1 text-[13px]" style={{ color: 'var(--fg-muted)' }}>
            <Loader2 size={14} className="animate-rev-spin" style={{ color: 'var(--accent-cobalt-solid)' }} />
            <span>正在生成回复…</span>
          </div>
        )}

        {/* Interrupt Notices */}
        {turn.interrupts.map((intr) => (
          <div
            key={intr.seq}
            className="flex items-center gap-2 rounded-[10px] px-3 py-2 text-[12.5px]"
            style={{
              backgroundColor: 'var(--accent-amber-soft)',
              color: 'var(--accent-amber-solid)',
            }}
          >
            <PauseCircle size={14} />
            <span>{intr.message}</span>
            {intr.message === '已手动停止生成' && turn.steps.some((step) => step.content) && (
              <span className="text-[var(--fg-secondary)]">应你的要求结束本轮，已保留生成的内容。</span>
            )}
          </div>
        ))}

        {/* Error Notices */}
        {turn.errors.map((err) => (
          <div
            key={err.seq}
            className="flex items-start gap-2 rounded-[12px] px-3.5 py-2.5 text-[13px]"
            style={{
              backgroundColor: 'var(--accent-coral-soft)',
              color: 'var(--accent-coral-solid)',
            }}
          >
            <AlertCircle size={15} className="mt-0.5 shrink-0" />
            <div className="min-w-0">
              <div className="font-medium">
                执行异常{err.statusCode ? ` (${err.statusCode})` : ''}
              </div>
              <div className="mt-0.5 break-words text-[12.5px]" style={{ color: 'var(--fg-primary)' }}>
                {err.message}
              </div>
            </div>
          </div>
        ))}
      </div>
    </article>
  );
}

export function MessageStream({
  sessionId,
  passiveMemoryCard,
  hasActiveSession,
  streamItems,
  citationsByChunkId,
  activeGoalProgress,
  activeTaskTurn,
  primaryPendingApprovalId,
  isStreaming,
  reconnectingAttempt,
  loadingSession,
  eventsHasMore,
  loadingOlderEvents,
  streamError,
  onLoadOlderEvents,
  onQuickPrompt,
  onForkAtSeq,
  onSubmitApproval,
  onResolveInteraction,
  onPlanRequestModify,
  onOpenSubagentSession,
  onOpenFilePreview,
}: MessageStreamProps) {
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const readingAnchorRef = useRef<ReadingAnchor | null>(null);
  const lastTopRef = useRef(0);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const [pinnedTurnSeq, setPinnedTurnSeq] = useState<string | null>(null);
  const [showJumpButton, setShowJumpButton] = useState(false);
  const [windowStartOffset, setWindowStartOffset] = useState(0);
  const [activeTurnSeq, setActiveTurnSeq] = useState<number | null>(null);
  const [pulsingTurnSeq, setPulsingTurnSeq] = useState<number | null>(null);
  const pulseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const allTurns = useMemo<RenderTurn[]>(
    () =>
      streamItems
        .filter((i): i is { kind: 'turn'; turn: RenderTurn } => i.kind === 'turn')
        .map((i) => i.turn),
    [streamItems],
  );

  const lastNonSyntheticUserSeq = useMemo(() => {
    for (let i = allTurns.length - 1; i >= 0; i -= 1) {
      const t = allTurns[i];
      if (t && !t.isSynthetic && t.userContent.trim().length > 0) {
        return t.userSeq;
      }
    }
    return null;
  }, [allTurns]);

  const { visibleItems, hiddenItemCount } = useMemo(() => {
    const budgetTurns = MAX_RENDERED_TURNS + windowStartOffset;
    const budgetCards = MAX_RENDERED_CARDS + windowStartOffset * 2;
    let turnCount = 0;
    let cardCount = 0;
    let startIdx = streamItems.length;

    for (let i = streamItems.length - 1; i >= 0; i -= 1) {
      const item = streamItems[i]!;
      const itemCards =
        item.kind === 'turn'
          ? 1 + item.turn.steps.reduce((acc, s) => acc + 1 + s.toolCalls.length, 0)
          : 1;
      if (
        startIdx < streamItems.length &&
        (turnCount + (item.kind === 'turn' ? 1 : 0) > budgetTurns ||
          cardCount + itemCards > budgetCards)
      ) {
        break;
      }
      if (item.kind === 'turn') turnCount += 1;
      cardCount += itemCards;
      startIdx = i;
    }

    if (pinnedTurnSeq !== null) {
      const pinnedIndex = streamItems.findIndex(
        (item) => item.kind === 'turn' && String(item.turn.userSeq) === pinnedTurnSeq,
      );
      if (pinnedIndex >= 0) startIdx = Math.min(startIdx, pinnedIndex);
    }
    return {
      visibleItems: streamItems.slice(startIdx),
      hiddenItemCount: startIdx,
    };
  }, [streamItems, windowStartOffset, pinnedTurnSeq]);

  useEffect(() => {
    setWindowStartOffset(0);
  }, [streamItems.length === 0]);

  useEffect(() => {
    return () => {
      if (pulseTimerRef.current !== null) clearTimeout(pulseTimerRef.current);
    };
  }, []);

  const captureScroll = useCallback((el: HTMLDivElement) => {
    lastTopRef.current = el.scrollTop;
    const sticky = el.scrollHeight - el.scrollTop - el.clientHeight <= STICKY_BOTTOM_THRESHOLD_PX;
    if (sticky && stickToBottomRef.current) return;
    if (sticky) {
      readingAnchorRef.current = null;
      setPinnedTurnSeq(null);
    } else {
      const anchor = readAnchor(el);
      readingAnchorRef.current = anchor;
      if (stickToBottomRef.current) setPinnedTurnSeq(anchor?.turnSeq ?? null);
    }
    stickToBottomRef.current = sticky;
    setShowJumpButton(!sticky);
  }, []);

  const handleScroll = useCallback(() => {
    const el = viewportRef.current;
    if (el && Math.abs(el.scrollTop - lastTopRef.current) > 0.5) captureScroll(el);
  }, [captureScroll]);

  const settleViewport = useCallback(() => {
    const el = viewportRef.current;
    if (!el || !contentRef.current) return;
    // A user/programmatic scroll can precede its native scroll event.
    if (Math.abs(el.scrollTop - lastTopRef.current) > 0.5) captureScroll(el);
    if (stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    } else if (readingAnchorRef.current) {
      const { turnSeq, block, offset } = readingAnchorRef.current;
      const turn = el.querySelector<HTMLElement>(`[data-turn-seq="${turnSeq}"]`);
      const target = block < 0 ? turn : turn?.querySelectorAll<HTMLElement>(READING_BLOCKS)[block];
      if (target) {
        const drift = target.getBoundingClientRect().top - el.getBoundingClientRect().top - offset;
        if (Math.abs(drift) > 0.5) el.scrollTop += drift;
      }
    }
    lastTopRef.current = el.scrollTop;
  }, [captureScroll]);

  useLayoutEffect(() => {
    settleViewport();
  }, [visibleItems, isStreaming, settleViewport]);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const content = contentRef.current;
    if (!viewport || !content || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(settleViewport);
    observer.observe(viewport);
    observer.observe(content);
    return () => observer.disconnect();
  }, [visibleItems.length === 0, settleViewport]);

  useEffect(() => {
    const root = viewportRef.current;
    if (!root || allTurns.length === 0 || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            const raw = (entry.target as HTMLElement).dataset.turnSeq;
            if (raw !== undefined) {
              const parsed = Number.parseInt(raw, 10);
              if (!Number.isNaN(parsed)) {
                setActiveTurnSeq(parsed);
              }
            }
          }
        }
      },
      { root, rootMargin: '-15% 0px -65% 0px', threshold: 0.05 },
    );

    const nodes = root.querySelectorAll<HTMLElement>('[data-turn-seq]');
    nodes.forEach((node) => observer.observe(node));
    return () => observer.disconnect();
  }, [visibleItems, allTurns.length]);

  const jumpToBottom = () => {
    const el = viewportRef.current;
    if (!el) return;
    stickToBottomRef.current = true;
    readingAnchorRef.current = null;
    setPinnedTurnSeq(null);
    setShowJumpButton(false);
    el.scrollTop = el.scrollHeight;
    lastTopRef.current = el.scrollTop;
  };

  const handleJumpToTurn = useCallback((userSeq: number) => {
    const el = viewportRef.current;
    if (!el) return;
    setActiveTurnSeq(userSeq);
    const target = el.querySelector<HTMLElement>(`[data-turn-seq="${userSeq}"]`);
    if (target) {
      el.scrollTop += target.getBoundingClientRect().top - el.getBoundingClientRect().top;
      captureScroll(el);
      setPulsingTurnSeq(userSeq);
      if (pulseTimerRef.current !== null) clearTimeout(pulseTimerRef.current);
      pulseTimerRef.current = setTimeout(() => setPulsingTurnSeq(null), 620);
    } else {
      setWindowStartOffset((prev) => prev + 60);
      window.requestAnimationFrame(() => {
        const revealed = viewportRef.current?.querySelector<HTMLElement>(
          `[data-turn-seq="${userSeq}"]`,
        );
        if (revealed) {
          el.scrollTop += revealed.getBoundingClientRect().top - el.getBoundingClientRect().top;
          captureScroll(el);
        }
      });
    }
  }, [captureScroll]);

  const activePlanTurn = activeTaskTurn?.mode === 'plan' ? activeTaskTurn : null;
  const showWelcome = !loadingSession && visibleItems.length === 0;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      {activeGoalProgress && <GoalBanner progress={activeGoalProgress} isRunning={Boolean(activeTaskTurn?.isRunning)} />}
      {activePlanTurn && (
        <div data-testid="plan-monitor-banner" className="flex min-h-9 shrink-0 items-center gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 text-xs text-[var(--fg-iris)]">
          <ClipboardList size={14} aria-hidden="true" />
          <span className="font-medium">Plan</span>
          <span className="text-[var(--fg-secondary)]">
            {activePlanTurn.isRunning
              ? activePlanTurn.planPhase === 'plan_approved' ? '正在执行计划' : '正在拟定方案'
              : activePlanTurn.steps.some((step) => step.toolCalls.some(
                (call) => call.name === 'submit_plan' && call.status === 'awaiting_approval',
              )) ? '等待计划审批' : '等待确认'}
          </span>
        </div>
      )}

      {/* Reconnecting Banner */}
      {reconnectingAttempt > 0 && (
        <div
          className="flex items-center justify-center gap-2 py-1.5 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            color: 'var(--accent-amber-solid)',
          }}
        >
          <Loader2 size={12} className="animate-rev-spin" />
          <span className="tabular-nums">
            连接重连中（第 {reconnectingAttempt} 次）…
          </span>
        </div>
      )}

      {/* Inner-left 16px Conversation Navigator Rail (only when turns exist) */}
      {allTurns.length > 0 && (
        <NavigatorRail
          turns={allTurns}
          activeTurnSeq={activeTurnSeq}
          onJumpToTurn={handleJumpToTurn}
        />
      )}

      {showWelcome ? (
        <div
          ref={viewportRef}
          data-chat-scroll="true"
          className="rev-scroll flex flex-1 flex-col overflow-y-auto"
        >
          <WelcomeView onSelectPrompt={onQuickPrompt} />
        </div>
      ) : (
        <div
          ref={viewportRef}
          data-chat-scroll="true"
          onScroll={handleScroll}
          className="rev-scroll flex-1 overflow-y-auto px-5 pb-6 pt-4 [overflow-anchor:none] sm:pl-7"
        >
          <div ref={contentRef} className="mx-auto w-full min-w-0 max-w-[760px]">
            {loadingSession ? (
              <div
                className="flex items-center justify-center gap-2 py-20 text-[13.5px]"
                style={{ color: 'var(--fg-muted)' }}
              >
                <Loader2 size={16} className="animate-rev-spin" />
                <span>正在加载对话…</span>
              </div>
            ) : (
              <div className="space-y-7">
                {eventsHasMore && hasActiveSession && (
                  <div className="flex justify-center">
                    <button
                      type="button"
                      disabled={loadingOlderEvents}
                      onClick={onLoadOlderEvents}
                      className="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
                      style={{
                        backgroundColor: 'var(--bg-subtle)',
                        color: 'var(--fg-secondary)',
                      }}
                    >
                      {loadingOlderEvents ? (
                        <Loader2 size={12} className="animate-rev-spin" />
                      ) : (
                        <History size={12} />
                      )}
                      <span>{loadingOlderEvents ? '加载更早消息…' : '加载更早历史消息'}</span>
                    </button>
                  </div>
                )}

                {hiddenItemCount > 0 && (
                  <div className="flex justify-center">
                    <button
                      type="button"
                      data-testid="expand-older-turns-btn"
                      onClick={() => setWindowStartOffset((v) => v + 60)}
                      className="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
                      style={{
                        backgroundColor: 'var(--bg-subtle)',
                        color: 'var(--fg-secondary)',
                      }}
                    >
                      <History size={12} />
                      <span className="tabular-nums">
                        还有 {hiddenItemCount} 段更早对话（点击展开）
                      </span>
                    </button>
                  </div>
                )}

                {visibleItems.map((item) =>
                  item.kind === 'compaction' ? (
                    <CompactionDivider key={item.compaction.id} item={item.compaction} />
                  ) : (
                    <TurnView
                      key={item.turn.id}
                      turn={item.turn}
                      isMonitored={item.turn === activeTaskTurn}
                      sessionId={sessionId}
                      isLastUserMessage={item.turn.userSeq === lastNonSyntheticUserSeq}
                      citationsByChunkId={citationsByChunkId}
                      primaryPendingApprovalId={primaryPendingApprovalId}
                      isStreaming={isStreaming}
                      highlighted={pulsingTurnSeq === item.turn.userSeq}
                      onForkAtSeq={onForkAtSeq}
                      onSubmitApproval={onSubmitApproval}
                      onResolveInteraction={onResolveInteraction}
                      onPlanRequestModify={onPlanRequestModify}
                      onOpenSubagentSession={onOpenSubagentSession}
                      onOpenFilePreview={onOpenFilePreview}
                    />
                  ),
                )}

                {passiveMemoryCard}

                {streamError && (
                  <div
                    className="flex items-start gap-2 rounded-[12px] px-3.5 py-2.5 text-[13px]"
                    style={{
                      backgroundColor: 'var(--accent-coral-soft)',
                      color: 'var(--accent-coral-solid)',
                    }}
                  >
                    <AlertCircle size={15} className="mt-0.5 shrink-0" />
                    <span>{streamError}</span>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Floating Scroll-to-Bottom Pill */}
      {showJumpButton && (
        <button
          type="button"
          onClick={jumpToBottom}
          className="optical-popover absolute bottom-4 right-6 z-20 flex h-8 items-center gap-1.5 rounded-full px-3 text-[12px] font-medium transition-transform hover:scale-[1.03]"
          style={{ color: 'var(--fg-primary)' }}
        >
          <ArrowDown size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />
          <span>回到最新</span>
        </button>
      )}
    </div>
  );
}
