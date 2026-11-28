import { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Layers,
  Loader2,
  MessageSquare,
  ShieldAlert,
  X,
  XCircle,
} from 'lucide-react';
import { getEvalTaskTrajectoryApi } from '@/api/client';
import { TurnView } from '@/components/chat/MessageStream';
import { EventLogTab } from '@/components/inspector/EventLogTab';
import { PromptBlocksTab } from '@/components/inspector/PromptBlocksTab';
import { buildClientPromptView } from '@/core/evalPromptBlocks';
import { formatCompactTokens, projectSessionUiState } from '@/core/eventProjector';
import type { EvalRunDetailOut, EvalTaskRowOut, EvalTaskTrajectoryOut } from '@/types/api';

type ReplayArm = 'g1' | 'g2';
type ReplaySubTab = 'stream' | 'prompt' | 'events';

interface TrajectoryReplayDrawerProps {
  run: EvalRunDetailOut;
  task: EvalTaskRowOut | null;
  onClose: () => void;
}

/**
 * 560px right slide-over Isomorphic Trajectory Replay Drawer (§4.5 #4).
 * Feeds recorded offline SessionEvent[] directly into eventProjector + TurnView + PromptBlocksTab + EventLogTab.
 */
export function TrajectoryReplayDrawer({ run, task, onClose }: TrajectoryReplayDrawerProps) {
  const [arm, setArm] = useState<ReplayArm>('g2');
  const [subTab, setSubTab] = useState<ReplaySubTab>('stream');
  const [trajectory, setTrajectory] = useState<EvalTaskTrajectoryOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!task) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [task, onClose]);

  useEffect(() => {
    if (!task) return;
    setTrajectory(null);
    setError(null);
    if (!run.has_trajectories) {
      setLoading(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    void getEvalTaskTrajectoryApi(run.run_id, task.task_id)
      .then((res) => {
        if (!cancelled) {
          setTrajectory(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : '加载轨迹失败');
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [run.run_id, run.has_trajectories, task]);

  const activeEvents = useMemo(() => {
    if (!trajectory) return [];
    return arm === 'g1' ? trajectory.g1_events : trajectory.g2_events;
  }, [trajectory, arm]);

  const projected = useMemo(
    () => projectSessionUiState(activeEvents, { defaultModel: run.model_id }),
    [activeEvents, run.model_id],
  );

  const clientPromptView = useMemo(
    () =>
      activeEvents.length > 0
        ? buildClientPromptView(`${run.run_id}-${task?.task_id ?? ''}-${arm}`, activeEvents)
        : null,
    [activeEvents, run.run_id, task?.task_id, arm],
  );

  if (!task) return null;

  const armSummary = arm === 'g1' ? task.g1 : task.g2;
  const armStamp = trajectory?.env_stamps?.[arm];

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/45"
      onClick={onClose}
    >
      <div
        data-testid="eval-replay-drawer"
        className="flex h-full w-full max-w-[560px] flex-col overflow-hidden"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          borderLeft: '1px solid var(--border-strong)',
          boxShadow: 'var(--shadow-popover)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          className="flex shrink-0 items-center justify-between gap-3 px-4 py-3"
          style={{ borderBottom: '1px solid var(--border-subtle)' }}
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="font-mono text-[13.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
                同构轨迹回放 · {task.task_id}
              </span>
              <span
                className="rounded-full px-2 py-0.5 font-mono text-[10px] font-medium"
                style={{
                  backgroundColor: armSummary.correct
                    ? 'var(--accent-emerald-soft)'
                    : 'var(--accent-coral-soft)',
                  color: armSummary.correct
                    ? 'var(--accent-emerald-solid)'
                    : 'var(--accent-coral-solid)',
                }}
              >
                {arm.toUpperCase()} {armSummary.correct ? 'PASS' : 'FAIL'}
              </span>
            </div>
            {armStamp?.combined_hash && (
              <div className="mt-0.5 font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
                EnvStamp: {armStamp.combined_hash.slice(0, 16)}…
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={onClose}
            className="rounded-[6px] p-1.5 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="关闭回放抽屉"
          >
            <X size={15} />
          </button>
        </div>

        {/* Arm Switcher + Metrics Strip */}
        <div
          className="shrink-0 space-y-2.5 px-4 py-3"
          style={{
            backgroundColor: 'var(--bg-tonal-2)',
            borderBottom: '1px solid var(--border-subtle)',
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <div
              className="grid grid-cols-2 rounded-[8px] p-0.5 text-[11.5px]"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-subtle)',
              }}
            >
              {(['g1', 'g2'] as const).map((id) => {
                const active = arm === id;
                return (
                  <button
                    key={id}
                    type="button"
                    data-replay-arm={id}
                    onClick={() => setArm(id)}
                    className="rounded-[6px] px-3 py-1 font-medium transition-colors"
                    style={{
                      backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                      color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    }}
                  >
                    {id === 'g1' ? 'G1 自主检索' : 'G2 + Hybrid RAG'}
                  </button>
                );
              })}
            </div>

            {run.has_trajectories && (
              <div className="flex items-center gap-1">
                {(
                  [
                    { id: 'stream', label: '轨迹', icon: MessageSquare },
                    { id: 'prompt', label: '积木', icon: Layers },
                    { id: 'events', label: '事件', icon: Activity },
                  ] as const
                ).map((t) => {
                  const Icon = t.icon;
                  const active = subTab === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      data-replay-tab={t.id}
                      onClick={() => setSubTab(t.id)}
                      className="flex items-center gap-1 rounded-[6px] px-2 py-1 text-[11.5px] font-medium"
                      style={{
                        backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                        color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                      }}
                    >
                      <Icon size={12} />
                      <span>{t.label}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="tabular-nums grid grid-cols-4 gap-2 font-mono text-[11px]">
            <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
              <div style={{ color: 'var(--fg-placeholder)' }}>Steps</div>
              <div style={{ color: 'var(--fg-primary)' }}>{armSummary.steps}</div>
            </div>
            <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
              <div style={{ color: 'var(--fg-placeholder)' }}>Latency</div>
              <div style={{ color: 'var(--fg-primary)' }}>
                {(armSummary.latency_ms / 1000).toFixed(1)}s
              </div>
            </div>
            <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
              <div style={{ color: 'var(--fg-placeholder)' }}>Tokens</div>
              <div style={{ color: 'var(--fg-primary)' }}>
                {formatCompactTokens(armSummary.total_tokens)}
              </div>
            </div>
            <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
              <div style={{ color: 'var(--fg-placeholder)' }}>Cost</div>
              <div style={{ color: 'var(--accent-emerald-solid)' }}>
                ¥{armSummary.cost_cny.toFixed(4)}
              </div>
            </div>
          </div>

          {task.gold_answer && (
            <div className="flex items-center gap-2 text-[11.5px]">
              {armSummary.correct ? (
                <CheckCircle2 size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
              ) : (
                <XCircle size={13} style={{ color: 'var(--accent-coral-solid)' }} />
              )}
              <span style={{ color: 'var(--fg-muted)' }}>Gold Answer:</span>
              <span className="font-mono font-medium" style={{ color: 'var(--fg-primary)' }}>
                {task.gold_answer}
              </span>
            </div>
          )}
        </div>

        {/* Body */}
        <div className="min-h-0 flex-1 overflow-hidden">
          {!run.has_trajectories ? (
            <div className="p-5">
              <div
                className="rounded-[12px] p-4 text-[12.5px]"
                style={{
                  backgroundColor: 'var(--accent-amber-soft)',
                  border: '1px solid var(--accent-amber-border)',
                  color: 'var(--accent-amber-solid)',
                }}
              >
                <div className="flex items-center gap-2 font-semibold">
                  <ShieldAlert size={15} />
                  <span>Canary 防泄漏保护 · 明文轨迹已脱敏</span>
                </div>
                <p className="mt-2 leading-relaxed" style={{ color: 'var(--fg-secondary)' }}>
                  本批次（<code className="font-mono">{run.run_id}</code>）遵守 BrowseComp-Plus 官方
                  Canary 防泄漏策略，仓库仅保留脱敏统计指标，不含明文题面与单题轨迹。请切换至{' '}
                  <code className="font-mono">synthetic-deepseek-v41-flash</code> 批次体验完整
                  G1/G2 同构事件轨迹与 Prompt 积木回放。
                </p>
              </div>
            </div>
          ) : loading ? (
            <div className="flex h-full items-center justify-center gap-2 text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
              <Loader2 size={15} className="animate-rev-spin" />
              <span>按需加载 {task.task_id} 录制事件日志…</span>
            </div>
          ) : error ? (
            <div className="p-5 text-[12.5px]" style={{ color: 'var(--accent-coral-solid)' }}>
              {error}
            </div>
          ) : subTab === 'stream' ? (
            <div className="rev-scroll h-full space-y-5 overflow-y-auto p-4">
              {projected.turns.map((turn) => (
                <TurnView
                  key={turn.id}
                  turn={turn}
                  isPulsing={false}
                  primaryPendingApprovalId={null}
                  isStreaming={false}
                  readOnly
                  citationsByChunkId={projected.citationsByChunkId}
                />
              ))}
            </div>
          ) : subTab === 'prompt' ? (
            <PromptBlocksTab
              promptView={clientPromptView}
              loading={false}
              cumulativeCostUsd={armSummary.cost_usd}
              onRefresh={() => {}}
            />
          ) : (
            <EventLogTab
              annotatedEvents={projected.annotatedEvents}
              eventsHasMore={false}
              eventsTotalCount={projected.annotatedEvents.length}
              loadingOlderEvents={false}
              onLoadOlderEvents={() => {}}
              onForkAtSeq={() => {}}
            />
          )}
        </div>
      </div>
    </div>
  );
}
