import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ArrowLeft,
  BarChart3,
  CheckCircle2,
  Fingerprint,
  Lock,
  Moon,
  PlayCircle,
  ShieldAlert,
  Sun,
  XCircle,
} from 'lucide-react';
import { getEvalRunApi, listEvalRunsApi } from '@/api/client';
import {
  BootstrapErrorBarChart,
  FailureAttributionChart,
} from '@/components/eval/EvalCharts';
import { TrajectoryReplayDrawer } from '@/components/eval/TrajectoryReplayDrawer';
import { formatCompactTokens } from '@/core/eventProjector';
import { useUiStore } from '@/stores/uiStore';
import type {
  EvalFailureCategory,
  EvalOutcomeTag,
  EvalRunDetailOut,
  EvalRunListItemOut,
  EvalTaskRowOut,
} from '@/types/api';

type OutcomeFilter = 'all' | EvalOutcomeTag;
type FailureFilter = 'all' | Exclude<EvalFailureCategory, 'none'>;

function pct(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

function signedPct(v: number): string {
  const sign = v > 0 ? '+' : '';
  return `${sign}${(v * 100).toFixed(1)}%`;
}

export function EvalDashboardPage() {
  const navigate = useNavigate();
  const { runId: routeRunId } = useParams<{ runId?: string }>();
  const { theme, toggleTheme } = useUiStore();

  const [runs, setRuns] = useState<EvalRunListItemOut[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(routeRunId ?? null);
  const [detail, setDetail] = useState<EvalRunDetailOut | null>(null);
  const [loadingRuns, setLoadingRuns] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [outcomeFilter, setOutcomeFilter] = useState<OutcomeFilter>('all');
  const [failureFilter, setFailureFilter] = useState<FailureFilter>('all');
  const [replayTask, setReplayTask] = useState<EvalTaskRowOut | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoadingRuns(true);
    void listEvalRunsApi()
      .then((list) => {
        if (cancelled) return;
        setRuns(list);
        setLoadingRuns(false);
        const preferred =
          routeRunId && list.some((r) => r.run_id === routeRunId)
            ? routeRunId
            : (list[0]?.run_id ?? null);
        setSelectedRunId(preferred);
        if (preferred && routeRunId !== preferred) {
          navigate(`/eval/${encodeURIComponent(preferred)}`, { replace: true });
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : '加载评测批次列表失败');
          setLoadingRuns(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [routeRunId, navigate]);

  useEffect(() => {
    if (!selectedRunId) return;
    let cancelled = false;
    setLoadingDetail(true);
    setReplayTask(null);
    void getEvalRunApi(selectedRunId)
      .then((res) => {
        if (!cancelled) {
          setDetail(res);
          setLoadingDetail(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : '加载评测详情失败');
          setLoadingDetail(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunId]);

  const filteredTasks = useMemo(() => {
    if (!detail) return [];
    return detail.tasks.filter((t) => {
      if (outcomeFilter !== 'all' && t.outcome_tag !== outcomeFilter) return false;
      if (
        failureFilter !== 'all' &&
        t.g1.failure_category !== failureFilter &&
        t.g2.failure_category !== failureFilter
      ) {
        return false;
      }
      return true;
    });
  }, [detail, outcomeFilter, failureFilter]);

  const g1 = detail?.arms.g1;
  const g2 = detail?.arms.g2;
  const boot = detail?.paired_bootstrap_accuracy;

  return (
    <div
      data-testid="eval-dashboard-page"
      className="rev-scroll flex h-full w-full flex-col overflow-y-auto"
      style={{ backgroundColor: 'var(--bg-tonal-2)', color: 'var(--fg-primary)' }}
    >
      {/* Top Experiment Contract Banner (§4.5 #1) */}
      <header
        className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-3 px-5 py-3"
        style={{
          backgroundColor: 'var(--surface-glass)',
          backdropFilter: 'blur(14px)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={() => navigate('/workbench')}
            className="flex h-8 items-center gap-1.5 rounded-[7px] px-2.5 text-[12px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
            style={{
              border: '1px solid var(--border-card)',
              color: 'var(--fg-secondary)',
            }}
          >
            <ArrowLeft size={13} />
            <span>返回工作台</span>
          </button>

          <div className="flex items-center gap-1.5">
            <BarChart3 size={16} style={{ color: 'var(--accent-cobalt-solid)' }} />
            <h1 className="text-[14.5px] font-semibold tracking-tight">离线消融评测看板</h1>
          </div>

          <select
            data-testid="eval-run-selector"
            value={selectedRunId ?? ''}
            onChange={(e) => {
              const next = e.target.value;
              setSelectedRunId(next);
              navigate(`/eval/${encodeURIComponent(next)}`);
            }}
            className="h-8 rounded-[7px] px-2.5 font-mono text-[12px] outline-none"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-card)',
              color: 'var(--fg-primary)',
            }}
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.run_id} ({r.num_tasks} tasks)
              </option>
            ))}
          </select>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {detail && (
            <>
              <span
                className="rounded-full px-2.5 py-1 font-mono text-[11px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-3)',
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-secondary)',
                }}
              >
                {detail.model_id}
              </span>

              <span
                data-testid="eval-envstamp-pill"
                title={`system_prompt: ${detail.env_stamp.system_prompt_sha256}\ntools: ${detail.env_stamp.tools_sha256}\ncorpus: ${detail.env_stamp.corpus_sha256}`}
                className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-mono text-[11px]"
                style={{
                  backgroundColor: 'var(--accent-cobalt-soft)',
                  border: '1px solid var(--accent-cobalt-border)',
                  color: 'var(--accent-cobalt-solid)',
                }}
              >
                <Fingerprint size={12} />
                <span>EnvStamp {detail.env_stamp.combined_hash.slice(0, 12)}</span>
              </span>

              <span
                className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-mono text-[11px] font-medium"
                style={{
                  backgroundColor: 'var(--accent-emerald-soft)',
                  border: '1px solid var(--accent-emerald-border)',
                  color: 'var(--accent-emerald-solid)',
                }}
              >
                <Lock size={11} />
                <span>RuntimeMode: {detail.runtime_mode.toUpperCase()}</span>
              </span>

              {detail.canary_protected && (
                <span
                  className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-mono text-[11px]"
                  style={{
                    backgroundColor: 'var(--accent-amber-soft)',
                    border: '1px solid var(--accent-amber-border)',
                    color: 'var(--accent-amber-solid)',
                  }}
                >
                  <ShieldAlert size={11} />
                  <span>Canary Redacted</span>
                </span>
              )}
            </>
          )}

          <button
            type="button"
            onClick={toggleTheme}
            className="flex h-8 w-8 items-center justify-center rounded-[7px] hover:bg-[var(--hover-wash)]"
            style={{ border: '1px solid var(--border-subtle)', color: 'var(--fg-secondary)' }}
            aria-label="切换主题"
          >
            {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto w-full max-w-[1320px] flex-1 space-y-5 p-5">
        {error && (
          <div
            className="rounded-[10px] p-3 text-[12.5px]"
            style={{
              backgroundColor: 'var(--accent-coral-soft)',
              border: '1px solid var(--accent-coral-border)',
              color: 'var(--accent-coral-solid)',
            }}
          >
            {error}
          </div>
        )}

        {loadingRuns || (loadingDetail && !detail) ? (
          <div className="py-20 text-center text-[13px]" style={{ color: 'var(--fg-muted)' }}>
            正在加载离线评测批次与统计摘要…
          </div>
        ) : !detail || !g1 || !g2 || !boot ? (
          <div className="py-20 text-center text-[13px]" style={{ color: 'var(--fg-placeholder)' }}>
            暂无可用评测批次数据
          </div>
        ) : (
          <>
            {/* Dataset Meta Strip */}
            <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
              <span>
                数据集：<strong style={{ color: 'var(--fg-primary)' }}>{detail.dataset}</strong> ·{' '}
                <span className="tabular-nums font-mono">
                  {detail.num_tasks} 题 / {detail.num_docs.toLocaleString()} 篇文档
                </span>
              </span>
              <span className="tabular-nums font-mono text-[11.5px]">
                定价基准 ({detail.pricing.model_pattern})：缓存命中 ¥{detail.pricing.cached_input_per_1m_cny}/1M · 未命中 ¥
                {detail.pricing.input_per_1m_cny}/1M · 输出 ¥{detail.pricing.output_per_1m_cny}/1M
              </span>
            </div>

            {/* 4 Smoked Optical KPI Comparison Cards (§4.5 #2) */}
            <section className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
              {/* KPI 1: Accuracy */}
              <div className="optical-card rounded-[12px] p-4" data-testid="eval-kpi-accuracy">
                <div className="text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                  答题准确率（Accuracy · G2 vs G1）
                </div>
                <div className="tabular-nums mt-2 flex items-baseline gap-2 font-mono">
                  <span className="text-[24px] font-bold" style={{ color: 'var(--fg-primary)' }}>
                    {pct(g2.accuracy)}
                  </span>
                  <span
                    className="text-[12.5px] font-semibold"
                    style={{
                      color:
                        boot.delta_mean >= 0
                          ? 'var(--accent-emerald-solid)'
                          : 'var(--accent-coral-solid)',
                    }}
                  >
                    ({signedPct(boot.delta_mean)})
                  </span>
                </div>
                <div className="tabular-nums mt-1.5 font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  G1: {pct(g1.accuracy)} · 95% CI [{signedPct(boot.delta_ci_low)}, {signedPct(boot.delta_ci_high)}]
                </div>
              </div>

              {/* KPI 2: Gold Doc Recall */}
              <div className="optical-card rounded-[12px] p-4" data-testid="eval-kpi-recall">
                <div className="text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                  Gold Doc 黄金证据召回率
                </div>
                <div className="tabular-nums mt-2 flex items-baseline gap-2 font-mono">
                  <span className="text-[24px] font-bold" style={{ color: 'var(--fg-primary)' }}>
                    {pct(g2.gold_doc_recall)}
                  </span>
                  <span
                    className="text-[12.5px] font-semibold"
                    style={{
                      color:
                        g2.gold_doc_recall >= g1.gold_doc_recall
                          ? 'var(--accent-emerald-solid)'
                          : 'var(--accent-coral-solid)',
                    }}
                  >
                    ({signedPct(g2.gold_doc_recall - g1.gold_doc_recall)})
                  </span>
                </div>
                <div className="tabular-nums mt-1.5 font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  G1 纯自主检索: {pct(g1.gold_doc_recall)}
                </div>
              </div>

              {/* KPI 3: Interaction Efficiency */}
              <div className="optical-card rounded-[12px] p-4" data-testid="eval-kpi-efficiency">
                <div className="text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                  平均交互效率（Steps · Latency）
                </div>
                <div className="tabular-nums mt-2 flex items-baseline gap-2 font-mono">
                  <span className="text-[24px] font-bold" style={{ color: 'var(--fg-primary)' }}>
                    {g2.avg_steps.toFixed(2)}
                  </span>
                  <span className="text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
                    steps · {(g2.avg_latency_ms / 1000).toFixed(1)}s
                  </span>
                </div>
                <div className="tabular-nums mt-1.5 font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  G1: {g1.avg_steps.toFixed(2)} steps · {(g1.avg_latency_ms / 1000).toFixed(1)}s
                </div>
              </div>

              {/* KPI 4: Token, Cache Hit Rate & CNY/USD Cost */}
              <div className="optical-card rounded-[12px] p-4" data-testid="eval-kpi-cost">
                <div className="text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                  单题均耗 Token · 缓存与双币成本
                </div>
                <div className="tabular-nums mt-2 flex items-baseline gap-2 font-mono">
                  <span className="text-[22px] font-bold" style={{ color: 'var(--accent-emerald-solid)' }}>
                    ¥{g2.avg_cost_cny.toFixed(4)}
                  </span>
                  <span className="text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
                    (${g2.avg_cost_usd.toFixed(5)})
                  </span>
                </div>
                <div className="tabular-nums mt-1.5 font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                  {formatCompactTokens(g2.avg_tokens)} tok · Cache {pct(g2.cache_hit_rate)} (G1 ¥
                  {g1.avg_cost_cny.toFixed(4)})
                </div>
              </div>
            </section>

            {/* Dual-Column Hand-Crafted SVG Charts (§4.5 #3) */}
            <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <BootstrapErrorBarChart comparisons={detail.metric_comparisons} />
              <FailureAttributionChart
                attribution={detail.failure_attribution}
                numTasks={detail.num_tasks}
              />
            </section>

            {/* Bottom Task Breakdown Table + Replay Trigger (§4.5 #4) */}
            <section className="optical-card overflow-hidden rounded-[12px]">
              <div
                className="flex flex-wrap items-center justify-between gap-2.5 px-4 py-3"
                style={{ borderBottom: '1px solid var(--border-subtle)' }}
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      { id: 'all', label: `全部 (${detail.tasks.length})` },
                      { id: 'g2_win', label: `G2 收益 (${detail.outcome_counts.g2_win ?? 0})` },
                      { id: 'g2_loss', label: `G2 退化 (${detail.outcome_counts.g2_loss ?? 0})` },
                      {
                        id: 'both_correct',
                        label: `双臂正确 (${detail.outcome_counts.both_correct ?? 0})`,
                      },
                      {
                        id: 'both_wrong',
                        label: `双臂错误 (${detail.outcome_counts.both_wrong ?? 0})`,
                      },
                    ] as const
                  ).map((f) => {
                    const active = outcomeFilter === f.id;
                    return (
                      <button
                        key={f.id}
                        type="button"
                        onClick={() => setOutcomeFilter(f.id)}
                        className="rounded-full px-2.5 py-1 text-[11.5px] font-medium transition-colors"
                        style={{
                          backgroundColor: active ? 'var(--bg-tonal-4)' : 'var(--bg-tonal-0)',
                          border: `1px solid ${active ? 'var(--border-strong)' : 'var(--border-subtle)'}`,
                          color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                        }}
                      >
                        {f.label}
                      </button>
                    );
                  })}
                </div>

                <select
                  value={failureFilter}
                  onChange={(e) => setFailureFilter(e.target.value as FailureFilter)}
                  className="h-7 rounded-[6px] px-2 text-[11.5px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-secondary)',
                  }}
                >
                  <option value="all">全部失败归因</option>
                  <option value="unretrieved_gold">未召回 Gold Doc</option>
                  <option value="reasoning_error">已召回但推理判别错</option>
                  <option value="step_exhausted">触及步数上限耗尽</option>
                </select>
              </div>

              <div className="rev-scroll overflow-x-auto">
                <table className="w-full border-collapse text-left text-[12px]">
                  <thead>
                    <tr
                      style={{
                        backgroundColor: 'var(--bg-tonal-1)',
                        borderBottom: '1px solid var(--border-subtle)',
                        color: 'var(--fg-muted)',
                      }}
                    >
                      <th className="px-4 py-2.5 font-mono text-[11px]">Task ID</th>
                      <th className="px-4 py-2.5 text-[11px]">题目 / 脱敏摘要</th>
                      <th className="px-3 py-2.5 text-[11px]">G1 结果</th>
                      <th className="px-3 py-2.5 text-[11px]">G2 结果</th>
                      <th className="px-3 py-2.5 text-[11px]">步数 (G1→G2)</th>
                      <th className="px-3 py-2.5 text-[11px]">费用 CNY (G1→G2)</th>
                      <th className="px-4 py-2.5 text-right text-[11px]">同构回放</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTasks.length === 0 ? (
                      <tr>
                        <td
                          colSpan={7}
                          className="py-10 text-center text-[12px]"
                          style={{ color: 'var(--fg-placeholder)' }}
                        >
                          当前筛选条件下无题目记录
                        </td>
                      </tr>
                    ) : (
                      filteredTasks.map((t) => (
                        <tr
                          key={t.task_id}
                          data-testid="eval-task-row"
                          onClick={() => setReplayTask(t)}
                          className="cursor-pointer transition-colors hover:bg-[var(--hover-wash)]"
                          style={{ borderBottom: '1px solid var(--border-subtle)' }}
                        >
                          <td className="px-4 py-2.5 font-mono font-semibold" style={{ color: 'var(--fg-primary)' }}>
                            {t.task_id}
                          </td>
                          <td className="max-w-[360px] px-4 py-2.5">
                            <div className="truncate" style={{ color: 'var(--fg-secondary)' }}>
                              {t.query || '[Canary Redacted Query]'}
                            </div>
                          </td>
                          <td className="px-3 py-2.5">
                            <span
                              className="inline-flex items-center gap-1 font-mono text-[11px]"
                              style={{
                                color: t.g1.correct
                                  ? 'var(--accent-emerald-solid)'
                                  : 'var(--accent-coral-solid)',
                              }}
                            >
                              {t.g1.correct ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                              {t.g1.correct ? 'PASS' : t.g1.failure_category}
                            </span>
                          </td>
                          <td className="px-3 py-2.5">
                            <span
                              className="inline-flex items-center gap-1 font-mono text-[11px]"
                              style={{
                                color: t.g2.correct
                                  ? 'var(--accent-emerald-solid)'
                                  : 'var(--accent-coral-solid)',
                              }}
                            >
                              {t.g2.correct ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                              {t.g2.correct ? 'PASS' : t.g2.failure_category}
                            </span>
                          </td>
                          <td className="tabular-nums px-3 py-2.5 font-mono text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
                            {t.g1.steps} → {t.g2.steps}
                          </td>
                          <td className="tabular-nums px-3 py-2.5 font-mono text-[11.5px]" style={{ color: 'var(--fg-secondary)' }}>
                            ¥{t.g1.cost_cny.toFixed(4)} → ¥{t.g2.cost_cny.toFixed(4)}
                          </td>
                          <td className="px-4 py-2.5 text-right">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setReplayTask(t);
                              }}
                              className="inline-flex items-center gap-1 rounded-[6px] px-2.5 py-1 text-[11px] font-medium transition-colors hover:bg-[var(--bg-tonal-4)]"
                              style={{
                                backgroundColor: 'var(--accent-cobalt-soft)',
                                border: '1px solid var(--accent-cobalt-border)',
                                color: 'var(--accent-cobalt-solid)',
                              }}
                            >
                              <PlayCircle size={12} />
                              <span>{detail.has_trajectories ? '回放轨迹' : '查看指标'}</span>
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </main>

      {/* 560px Right Isomorphic Trajectory Replay Drawer */}
      {detail && (
        <TrajectoryReplayDrawer
          run={detail}
          task={replayTask}
          onClose={() => setReplayTask(null)}
        />
      )}
    </div>
  );
}
