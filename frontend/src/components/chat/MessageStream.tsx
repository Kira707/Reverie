import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowDown,
  Check,
  Copy,
  FileText,
  GitBranch,
  Loader2,
  Scissors,
  Sparkles,
  SquareSlash,
  Zap,
} from 'lucide-react';
import { isNearBottom } from '@/core/streamBatcher';
import { sharedStreamFeather } from '@/core/streamFeather';
import type { FileEntry, ProjectOut } from '@/types/api';
import type { GoalProgressSnapshot, RagCitation } from '@/types/events';
import type { CompactionDividerItem, RenderTurn, StreamItem } from '@/types/ui';
import { GoalBanner } from './GoalBanner';
import { HitlApprovalCard } from './HitlApprovalCard';
import { NavigatorRail } from './NavigatorRail';
import { PlanCard } from './PlanCard';
import { ReasoningBlock } from './ReasoningBlock';
import { SafeMarkdown } from './SafeMarkdown';
import { ToolCallCard } from './ToolCallCard';
import { UserBubble } from './UserBubble';

const MAX_RENDERED_TURNS = 60;
const MAX_RENDERED_CARDS = 120;

const QUICK_PROMPTS = [
  '先列出工作区内的所有文件，然后精读论文并总结其核心架构与实验结论。',
  '检索工作区文档中提到的关键方法或指标，并给出带原文件出处的结构化摘要。',
  '请用中文简述当前工作区文件的目录结构与主要内容。',
];

function StreamingFeatherMarkdown({
  content,
  isStreaming,
  citationsByChunkId,
  onJumpToCitation,
}: {
  content: string;
  isStreaming: boolean;
  citationsByChunkId: Record<string, RagCitation>;
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const prevLenRef = useRef(content.length);

  useEffect(() => {
    if (!isStreaming) {
      prevLenRef.current = content.length;
      return;
    }
    const delta = content.length - prevLenRef.current;
    prevLenRef.current = content.length;
    if (delta > 0) {
      sharedStreamFeather.pushTrailingDelta(containerRef.current, delta);
    }
  }, [content, isStreaming]);

  useEffect(() => {
    if (!isStreaming) {
      sharedStreamFeather.clear();
    }
  }, [isStreaming]);

  return (
    <div ref={containerRef} data-streaming-text={isStreaming ? 'true' : undefined}>
      <SafeMarkdown
        content={content}
        isStreaming={isStreaming}
        citationsByChunkId={citationsByChunkId}
        onJumpToCitation={onJumpToCitation}
      />
    </div>
  );
}

function CompactionDivider({ item }: { item: CompactionDividerItem }) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="my-5" data-testid="compaction-divider">
      <div className="flex items-center gap-3">
        <div
          className="h-px flex-1"
          style={{
            background: 'linear-gradient(90deg, transparent, var(--border-strong))',
          }}
        />
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px] transition-colors hover:bg-[var(--bg-tonal-4)]"
          style={{
            backgroundColor: 'var(--bg-tonal-3)',
            border: '1px solid var(--accent-amber-border)',
            color: 'var(--accent-amber-solid)',
          }}
        >
          <Scissors size={12} />
          <span className="tabular-nums">
            上下文已压缩（覆盖 #0 ~ #{item.coversToSeq}
            {item.prunedCount > 0 ? `，折叠 ${item.prunedCount} 项工具观测` : ''}）·{' '}
            {expanded ? '收起摘要' : '点击查看摘要'}
          </span>
        </button>
        <div
          className="h-px flex-1"
          style={{
            background: 'linear-gradient(90deg, var(--border-strong), transparent)',
          }}
        />
      </div>

      {expanded && (
        <div
          className="mt-2.5 rounded-[10px] p-3 text-[12.5px] leading-[1.6] whitespace-pre-wrap"
          style={{
            backgroundColor: 'var(--bg-tonal-0)',
            border: '1px solid var(--accent-amber-border)',
            color: 'var(--fg-secondary)',
          }}
        >
          {item.summary}
        </div>
      )}
    </div>
  );
}

interface TurnViewProps {
  turn: RenderTurn;
  isPulsing: boolean;
  primaryPendingApprovalId: string | null;
  isStreaming: boolean;
  readOnly?: boolean;
  citationsByChunkId: Record<string, RagCitation>;
  onForkAtSeq?: (seq: number) => void;
  onSubmitApproval?: (callId: string, approved: boolean, reason?: string) => void;
  onPlanRequestModify?: (callId: string, feedback: string) => void;
  onOpenSubagentSession?: (childSessionId: string) => void;
  onOpenFilePreview?: (path: string, startLine?: number, endLine?: number) => void;
}

export function TurnView({
  turn,
  isPulsing,
  primaryPendingApprovalId,
  isStreaming,
  readOnly = false,
  citationsByChunkId,
  onForkAtSeq,
  onSubmitApproval,
  onPlanRequestModify,
  onOpenSubagentSession,
  onOpenFilePreview,
}: TurnViewProps) {
  const [copiedSeq, setCopiedSeq] = useState<number | null>(null);

  const handleCopy = async (text: string, seq: number) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedSeq(seq);
      setTimeout(() => setCopiedSeq((cur) => (cur === seq ? null : cur)), 1400);
    } catch {
      // Clipboard API unavailable
    }
  };

  return (
    <section
      className={`space-y-3 transition-colors ${isPulsing ? 'rev-turn-pulse p-1.5 -m-1.5' : ''}`}
      data-turn-seq={turn.userSeq}
    >
      {turn.userSeq >= 0 && (
        <UserBubble
          content={turn.userContent}
          attachments={turn.userAttachments}
          seq={turn.userSeq}
          isSynthetic={turn.isSynthetic}
        />
      )}

      {/* Tail Context Injections */}
      {turn.injections.map((inj) => (
        <div
          key={`inj-${inj.seq}`}
          className="flex items-center gap-2 rounded-[8px] px-3 py-1.5 text-[11.5px]"
          style={{
            backgroundColor: 'var(--accent-emerald-soft)',
            border: '1px solid var(--accent-emerald-border)',
            color: 'var(--accent-emerald-solid)',
          }}
        >
          <Zap size={12} className="shrink-0" />
          <span className="font-mono">
            context/injected ({inj.source}: {inj.key})
          </span>
          <span className="ml-auto text-[11px]" style={{ color: 'var(--fg-muted)' }}>
            尾部追加 · 未污染头部缓存
          </span>
        </div>
      ))}

      {/* Assistant Steps */}
      <div className="space-y-2.5">
        {turn.steps.map((step) => {
          const hasText = step.content.trim().length > 0;
          const canForkStep =
            !readOnly && Boolean(onForkAtSeq) && step.assistantMessageSeq !== null && !turn.isRunning;

          return (
            <div key={step.id} className="space-y-1.5">
              <ReasoningBlock
                reasoning={step.reasoning}
                isStreaming={step.reasoningStreaming}
                hasContentStarted={hasText || step.toolCalls.length > 0}
                durationMs={step.reasoningDurationMs}
              />

              {step.toolCalls.length > 0 && (
                <div className="space-y-1">
                  {step.toolCalls.map((tc) => {
                    if (tc.name === 'submit_plan' && tc.planProposal && !readOnly && onSubmitApproval && onPlanRequestModify) {
                      return (
                        <PlanCard
                          key={tc.id}
                          item={tc}
                          submitting={isStreaming}
                          onApprove={(id) => onSubmitApproval(id, true)}
                          onRequestModify={onPlanRequestModify}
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
                          onApprove={(id) => onSubmitApproval(id, true)}
                          onDeny={(id, reason) => onSubmitApproval(id, false, reason)}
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
                <div className="group/msg">
                  <StreamingFeatherMarkdown
                    content={step.content}
                    isStreaming={step.contentStreaming}
                    citationsByChunkId={citationsByChunkId}
                    onJumpToCitation={onOpenFilePreview}
                  />

                  {canForkStep && (
                    <div className="mt-1.5 flex items-center gap-1.5 opacity-0 transition-opacity group-hover/msg:opacity-100 focus-within:opacity-100">
                      <button
                        type="button"
                        onClick={() => onForkAtSeq?.(step.assistantMessageSeq!)}
                        title={`从稳态回复 #${step.assistantMessageSeq} 派生新分支会话`}
                        className="flex items-center gap-1 rounded-[6px] px-2 py-1 text-[11px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
                        style={{
                          border: '1px solid var(--border-subtle)',
                          color: 'var(--fg-muted)',
                        }}
                      >
                        <GitBranch size={11} />
                        <span className="tabular-nums">Fork #{step.assistantMessageSeq}</span>
                      </button>

                      <button
                        type="button"
                        onClick={() => void handleCopy(step.content, step.assistantMessageSeq!)}
                        className="flex items-center gap-1 rounded-[6px] px-2 py-1 text-[11px] transition-colors hover:bg-[var(--hover-wash)]"
                        style={{
                          border: '1px solid var(--border-subtle)',
                          color: 'var(--fg-muted)',
                        }}
                      >
                        {copiedSeq === step.assistantMessageSeq ? (
                          <>
                            <Check size={11} style={{ color: 'var(--accent-emerald-solid)' }} />
                            <span>已复制</span>
                          </>
                        ) : (
                          <>
                            <Copy size={11} />
                            <span>复制</span>
                          </>
                        )}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}

        {/* Running Indicator */}
        {turn.isRunning && (
          <div className="flex items-center gap-2 py-1 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
            <Loader2
              size={13}
              className="animate-rev-spin"
              style={{ color: 'var(--mode-accent)' }}
            />
            <span>Reverie 正在推演与执行…</span>
          </div>
        )}

        {/* Interrupt Notices */}
        {turn.interrupts.map((intr) => (
          <div
            key={`intr-${intr.seq}`}
            className="flex items-center gap-2 rounded-[8px] px-3 py-2 text-[12px]"
            style={{
              backgroundColor: 'var(--bg-tonal-3)',
              border: '1px solid var(--border-card)',
              color: 'var(--fg-secondary)',
            }}
          >
            <SquareSlash size={13} style={{ color: 'var(--fg-muted)' }} />
            <span>已中断执行：{intr.message}</span>
            <span className="tabular-nums ml-auto font-mono text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
              #{intr.seq}
            </span>
          </div>
        ))}

        {/* Error Notices */}
        {turn.errors.map((err) => (
          <div
            key={`err-${err.seq}`}
            className="flex items-start gap-2 rounded-[8px] px-3 py-2 text-[12.5px]"
            style={{
              backgroundColor: 'var(--accent-coral-soft)',
              border: '1px solid var(--accent-coral-border)',
              color: 'var(--accent-coral-solid)',
            }}
          >
            <AlertCircle size={14} className="mt-0.5 shrink-0" />
            <div className="min-w-0 flex-1">
              <div className="font-medium">
                运行异常 ({err.stage}
                {err.statusCode ? ` · HTTP ${err.statusCode}` : ''})
              </div>
              <div className="mt-0.5 break-words text-[12px]" style={{ color: 'var(--fg-primary)' }}>
                {err.message}
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

/**
 * Bounded DOM window selector: caps visible tail to at most 60 turns and 120 top-level cards.
 */
function sliceBoundedItems(items: StreamItem[], extraBudget: number): StreamItem[] {
  const maxTurns = MAX_RENDERED_TURNS + extraBudget;
  const maxCards = MAX_RENDERED_CARDS + extraBudget * 2;
  let cardSum = 0;
  let turnCount = 0;
  let startIdx = items.length;

  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i]!;
    const itemCards =
      item.kind === 'compaction'
        ? 1
        : 1 +
          item.turn.steps.reduce(
            (acc, st) => acc + Math.max(1, st.toolCalls.length + (st.content ? 1 : 0)),
            0,
          );
    if (
      startIdx < items.length &&
      (turnCount >= maxTurns || cardSum + itemCards > maxCards)
    ) {
      break;
    }
    cardSum += itemCards;
    turnCount += 1;
    startIdx = i;
  }

  return items.slice(startIdx);
}

interface MessageStreamProps {
  project: ProjectOut | null;
  projectFiles: FileEntry[];
  streamItems: StreamItem[];
  citationsByChunkId: Record<string, RagCitation>;
  goalProgress: GoalProgressSnapshot | null;
  showGoalBanner: boolean;
  primaryPendingApprovalId: string | null;
  isStreaming: boolean;
  reconnectingAttempt: number;
  loadingSession: boolean;
  eventsHasMore: boolean;
  loadingOlderEvents: boolean;
  streamError: string | null;
  onLoadOlderEvents: () => void;
  onQuickPrompt: (prompt: string) => void;
  onForkAtSeq: (seq: number) => void;
  onSubmitApproval: (callId: string, approved: boolean, reason?: string) => void;
  onPlanRequestModify: (callId: string, feedback: string) => void;
  onOpenSubagentSession: (childSessionId: string) => void;
  onOpenFilePreview: (path: string, startLine?: number, endLine?: number) => void;
}

export function MessageStream({
  project,
  projectFiles,
  streamItems,
  citationsByChunkId,
  goalProgress,
  showGoalBanner,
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
  onPlanRequestModify,
  onOpenSubagentSession,
  onOpenFilePreview,
}: MessageStreamProps) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);
  const [showJumpButton, setShowJumpButton] = useState(false);
  const [windowStartOffset, setWindowStartOffset] = useState(0);
  const [activeTurnSeq, setActiveTurnSeq] = useState<number | null>(null);
  const [pulsingTurnSeq, setPulsingTurnSeq] = useState<number | null>(null);
  const pulseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const visibleItems = useMemo(
    () => sliceBoundedItems(streamItems, windowStartOffset),
    [streamItems, windowStartOffset],
  );
  const hiddenCount = streamItems.length - visibleItems.length;

  const allTurns = useMemo(
    () =>
      streamItems
        .filter((i): i is { kind: 'turn'; turn: RenderTurn } => i.kind === 'turn')
        .map((i) => i.turn),
    [streamItems],
  );

  useEffect(() => {
    if (allTurns.length > 0 && activeTurnSeq === null) {
      setActiveTurnSeq(allTurns[allTurns.length - 1]!.userSeq);
    }
  }, [allTurns, activeTurnSeq]);

  useEffect(() => {
    return () => {
      if (pulseTimerRef.current !== null) clearTimeout(pulseTimerRef.current);
      sharedStreamFeather.clear();
    };
  }, []);

  const handleScroll = useCallback(() => {
    const el = viewportRef.current;
    if (!el) return;
    const nearBottom = isNearBottom({
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
    });
    stickToBottomRef.current = nearBottom;
    setShowJumpButton(!nearBottom);
  }, []);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el || !stickToBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [streamItems, isStreaming]);

  const jumpToBottom = () => {
    const el = viewportRef.current;
    if (!el) return;
    stickToBottomRef.current = true;
    setShowJumpButton(false);
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  };

  const handleJumpToTurn = useCallback((userSeq: number) => {
    const el = viewportRef.current;
    if (!el) return;
    setActiveTurnSeq(userSeq);
    const target = el.querySelector<HTMLElement>(`[data-turn-seq="${userSeq}"]`);
    if (target) {
      stickToBottomRef.current = false;
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      setPulsingTurnSeq(userSeq);
      if (pulseTimerRef.current !== null) clearTimeout(pulseTimerRef.current);
      pulseTimerRef.current = setTimeout(() => setPulsingTurnSeq(null), 620);
    } else {
      // Turn is outside current bounded window -> expand window and jump on next frame
      setWindowStartOffset((prev) => prev + 60);
      window.requestAnimationFrame(() => {
        const revealed = viewportRef.current?.querySelector<HTMLElement>(
          `[data-turn-seq="${userSeq}"]`,
        );
        revealed?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    }
  }, []);

  const regularFiles = projectFiles.filter((f) => !f.is_dir);

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Sticky Goal Monitor Banner (§4.3 #6) */}
      {showGoalBanner && goalProgress && (
        <GoalBanner progress={goalProgress} isRunning={isStreaming} />
      )}

      {/* Reconnecting Banner */}
      {reconnectingAttempt > 0 && (
        <div
          className="flex items-center justify-center gap-2 py-1.5 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            borderBottom: '1px solid var(--accent-amber-border)',
            color: 'var(--accent-amber-solid)',
          }}
        >
          <Loader2 size={12} className="animate-rev-spin" />
          <span className="tabular-nums">
            SSE 断线重连中（第 {reconnectingAttempt} 次，通过 after_seq 无损补齐事件）…
          </span>
        </div>
      )}

      {/* Inner-left 16px Conversation Navigator Rail (§4.2 #2) */}
      <NavigatorRail
        turns={allTurns}
        activeTurnSeq={activeTurnSeq}
        onJumpToTurn={handleJumpToTurn}
      />

      <div
        ref={viewportRef}
        data-chat-scroll="true"
        onScroll={handleScroll}
        className="rev-scroll flex-1 overflow-y-auto px-5 py-6 sm:pl-7"
      >
        <div className="mx-auto w-full max-w-[780px]">
          {loadingSession ? (
            <div className="flex items-center justify-center gap-2 py-16 text-[13px]" style={{ color: 'var(--fg-muted)' }}>
              <Loader2 size={15} className="animate-rev-spin" />
              <span>正在从事件日志重建会话视图…</span>
            </div>
          ) : visibleItems.length === 0 ? (
            <div className="py-10">
              <div className="optical-card rounded-[14px] p-6">
                <div className="flex items-center gap-2.5">
                  <div
                    className="flex h-8 w-8 items-center justify-center rounded-[8px]"
                    style={{
                      backgroundColor: 'var(--mode-accent-soft)',
                      border: '1px solid var(--mode-accent-border)',
                      color: 'var(--mode-accent)',
                    }}
                  >
                    <Sparkles size={16} />
                  </div>
                  <div>
                    <h2 className="text-[15px] font-semibold">
                      {project?.name ?? 'Reverie 光学工作台'}
                    </h2>
                    <p className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      {project?.description ||
                        '事件溯源白盒 Agent 工作区 · 支持只读自主检索、Plan/Goal 自治、HITL 审批与产物预览'}
                    </p>
                  </div>
                </div>

                {regularFiles.length > 0 && (
                  <div className="mt-4">
                    <div className="mb-1.5 text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                      工作区已就绪文档（{regularFiles.length}）
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {regularFiles.slice(0, 8).map((f) => (
                        <span
                          key={f.path}
                          className="inline-flex items-center gap-1 rounded-[6px] px-2 py-1 font-mono text-[11.5px]"
                          style={{
                            backgroundColor: 'var(--bg-tonal-0)',
                            border: '1px solid var(--border-subtle)',
                            color: 'var(--fg-secondary)',
                          }}
                        >
                          <FileText size={11} style={{ color: 'var(--accent-cobalt-solid)' }} />
                          <span>{f.path}</span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                <div className="mt-5">
                  <div className="mb-2 text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                    快捷预置任务
                  </div>
                  <div className="grid gap-2">
                    {QUICK_PROMPTS.map((prompt) => (
                      <button
                        key={prompt}
                        type="button"
                        onClick={() => onQuickPrompt(prompt)}
                        className="rounded-[8px] px-3 py-2 text-left text-[12.5px] transition-colors hover:bg-[var(--bg-tonal-4)]"
                        style={{
                          backgroundColor: 'var(--bg-tonal-2)',
                          border: '1px solid var(--border-subtle)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-6">
              {(hiddenCount > 0 || eventsHasMore) && (
                <div className="flex justify-center">
                  <button
                    type="button"
                    disabled={loadingOlderEvents}
                    onClick={() => {
                      if (hiddenCount > 0) {
                        setWindowStartOffset((prev) => prev + 40);
                      } else {
                        onLoadOlderEvents();
                      }
                    }}
                    className="rounded-full px-3 py-1 text-[11.5px] transition-colors hover:bg-[var(--bg-tonal-4)] disabled:opacity-50"
                    style={{
                      backgroundColor: 'var(--bg-tonal-3)',
                      border: '1px solid var(--border-card)',
                      color: 'var(--fg-secondary)',
                    }}
                  >
                    {loadingOlderEvents
                      ? '加载更早事件…'
                      : hiddenCount > 0
                        ? `展开更早的 ${hiddenCount} 条对话记录`
                        : '加载更早历史分页'}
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
                    isPulsing={pulsingTurnSeq === item.turn.userSeq}
                    primaryPendingApprovalId={primaryPendingApprovalId}
                    isStreaming={isStreaming}
                    citationsByChunkId={citationsByChunkId}
                    onForkAtSeq={onForkAtSeq}
                    onSubmitApproval={onSubmitApproval}
                    onPlanRequestModify={onPlanRequestModify}
                    onOpenSubagentSession={onOpenSubagentSession}
                    onOpenFilePreview={onOpenFilePreview}
                  />
                ),
              )}

              {streamError && (
                <div
                  className="rounded-[8px] px-3 py-2 text-[12px]"
                  style={{
                    backgroundColor: 'var(--accent-coral-soft)',
                    border: '1px solid var(--accent-coral-border)',
                    color: 'var(--accent-coral-solid)',
                  }}
                >
                  流连接错误：{streamError}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Floating Stick-to-Bottom Pill when user scrolls up */}
      {showJumpButton && (
        <button
          type="button"
          onClick={jumpToBottom}
          className="optical-popover absolute bottom-3 right-5 z-20 flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12px] font-medium transition-transform hover:scale-[1.02]"
          style={{ color: 'var(--fg-primary)' }}
        >
          <ArrowDown size={13} style={{ color: 'var(--mode-accent)' }} />
          <span>{isStreaming ? '回到底部（运行中）' : '回到底部'}</span>
        </button>
      )}
    </div>
  );
}
