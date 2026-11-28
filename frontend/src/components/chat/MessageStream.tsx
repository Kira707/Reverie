import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowDown,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  History,
  Loader2,
  PauseCircle,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
} from 'lucide-react';
import { formatRelativeTime } from '@/core/formatTime';
import { sharedStreamFeather } from '@/core/streamFeather';
import type { GoalProgressOut, ProjectOut } from '@/types/api';
import type { RagCitation } from '@/types/events';
import type { CompactionDividerItem, RenderTurn, StreamItem } from '@/types/ui';
import { GoalBanner } from './GoalBanner';
import { HitlApprovalCard } from './HitlApprovalCard';
import { NavigatorRail } from './NavigatorRail';
import { PlanCard } from './PlanCard';
import { ReasoningBlock } from './ReasoningBlock';
import { SafeMarkdown } from './SafeMarkdown';
import { ToolCallCard } from './ToolCallCard';
import { UserBubble } from './UserBubble';
import { WelcomeView } from './WelcomeView';

const STICKY_BOTTOM_THRESHOLD_PX = 80;
const MAX_RENDERED_TURNS = 60;
const MAX_RENDERED_CARDS = 120;

const MODE_LABEL: Record<string, string> = {
  standard: '标准模式',
  plan: '计划模式',
  goal: '目标模式',
};

interface MessageStreamProps {
  project: ProjectOut | null;
  hasActiveSession: boolean;
  streamItems: StreamItem[];
  citationsByChunkId: Record<string, RagCitation>;
  goalProgress: GoalProgressOut | null;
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
  onForkAtSeq: (atSeq: number) => void;
  onSubmitApproval: (callId: string, approved: boolean, reason?: string) => void;
  onPlanRequestModify: (callId: string, feedback: string) => void;
  onOpenSubagentSession: (childSessionId: string) => void;
  onOpenFilePreview: (path: string, startLine?: number, endLine?: number) => void;
}

function CompactionDivider({ item }: { item: CompactionDividerItem }) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div data-testid="compaction-divider" className="my-5">
      <div className="flex items-center gap-3">
        <div className="h-px flex-1" style={{ backgroundColor: 'var(--border-subtle)' }} />
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-muted)' }}
        >
          {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          <span>历史上下文已自动压缩</span>
          {item.prunedCount > 0 && (
            <span className="tabular-nums">· 精简 {item.prunedCount} 项中间输出</span>
          )}
        </button>
        <div className="h-px flex-1" style={{ backgroundColor: 'var(--border-subtle)' }} />
      </div>

      {expanded && item.summary && (
        <div
          className="mt-2.5 rounded-[12px] px-4 py-3 text-[12.5px] leading-[1.65]"
          style={{
            backgroundColor: 'var(--bg-subtle)',
            color: 'var(--fg-secondary)',
          }}
        >
          <SafeMarkdown content={item.summary} />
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
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number) => void;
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

export interface TurnViewProps {
  turn: RenderTurn;
  isLastUserMessage?: boolean;
  citationsByChunkId: Record<string, RagCitation>;
  primaryPendingApprovalId?: string | null;
  isStreaming?: boolean;
  readOnly?: boolean;
  highlighted?: boolean;
  isPulsing?: boolean;
  onForkAtSeq?: (atSeq: number) => void;
  onSubmitApproval?: (callId: string, approved: boolean, reason?: string) => void;
  onPlanRequestModify?: (callId: string, feedback: string) => void;
  onOpenSubagentSession?: (childSessionId: string) => void;
  onOpenFilePreview?: (path: string, startLine?: number, endLine?: number) => void;
}

export function TurnView({
  turn,
  isLastUserMessage = false,
  citationsByChunkId,
  primaryPendingApprovalId = null,
  isStreaming = false,
  readOnly = false,
  highlighted = false,
  isPulsing = false,
  onSubmitApproval,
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
      {turn.injections.map((inj) => (
        <div
          key={inj.seq}
          className="flex items-center gap-1.5 py-0.5 text-[12px]"
          style={{ color: 'var(--fg-muted)' }}
        >
          <span>已加载上下文：{inj.key || inj.source}</span>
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
                  {step.toolCalls.map((tc) => {
                    if (
                      tc.name === 'submit_plan' &&
                      tc.planProposal &&
                      !readOnly &&
                      onSubmitApproval &&
                      onPlanRequestModify
                    ) {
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
  hasActiveSession,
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
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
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

    return {
      visibleItems: streamItems.slice(startIdx),
      hiddenItemCount: startIdx,
    };
  }, [streamItems, windowStartOffset]);

  useEffect(() => {
    setWindowStartOffset(0);
  }, [streamItems.length === 0]);

  useEffect(() => {
    return () => {
      if (pulseTimerRef.current !== null) clearTimeout(pulseTimerRef.current);
    };
  }, []);

  const handleScroll = useCallback(() => {
    const el = viewportRef.current;
    if (!el) return;
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const sticky = distFromBottom < STICKY_BOTTOM_THRESHOLD_PX;
    stickToBottomRef.current = sticky;
    setShowJumpButton(!sticky && streamItems.length > 0);
  }, [streamItems.length]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el || !stickToBottomRef.current) return;
    const raf = window.requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
    return () => window.cancelAnimationFrame(raf);
  }, [visibleItems, isStreaming]);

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
      setWindowStartOffset((prev) => prev + 60);
      window.requestAnimationFrame(() => {
        const revealed = viewportRef.current?.querySelector<HTMLElement>(
          `[data-turn-seq="${userSeq}"]`,
        );
        revealed?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    }
  }, []);

  const showWelcome = !loadingSession && visibleItems.length === 0;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Sticky Goal Monitor Banner */}
      {showGoalBanner && goalProgress && (
        <GoalBanner progress={goalProgress} isRunning={isStreaming} />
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
          className="rev-scroll flex-1 overflow-y-auto px-5 pb-6 pt-4 sm:pl-7"
        >
          <div className="mx-auto w-full max-w-[760px]">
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
                      isLastUserMessage={item.turn.userSeq === lastNonSyntheticUserSeq}
                      citationsByChunkId={citationsByChunkId}
                      primaryPendingApprovalId={primaryPendingApprovalId}
                      isStreaming={isStreaming}
                      highlighted={pulsingTurnSeq === item.turn.userSeq}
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
