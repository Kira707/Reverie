import type { EvalFailureBucketOut, EvalMetricComparisonOut } from '@/types/api';

function formatMetricValue(val: number, unit: string): string {
  if (unit === 'ratio') return `${(val * 100).toFixed(1)}%`;
  if (unit === 'ms') return val >= 1000 ? `${(val / 1000).toFixed(1)}s` : `${Math.round(val)}ms`;
  return val.toFixed(2);
}

function formatMetricDelta(val: number, unit: string): string {
  const sign = val > 0 ? '+' : '';
  if (unit === 'ratio') return `${sign}${(val * 100).toFixed(1)}%`;
  if (unit === 'ms') {
    return Math.abs(val) >= 1000
      ? `${sign}${(val / 1000).toFixed(1)}s`
      : `${sign}${Math.round(val)}ms`;
  }
  return `${sign}${val.toFixed(2)}`;
}

/**
 * Pure lightweight hand-crafted SVG horizontal 95% CI Error-Bar Chart (zero chart library deps).
 */
export function BootstrapErrorBarChart({
  comparisons,
}: {
  comparisons: EvalMetricComparisonOut[];
}) {
  return (
    <div
      data-testid="eval-ci-chart"
      className="optical-card flex flex-col rounded-[12px] p-4"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <div>
          <h3 className="text-[13.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
            G1 vs G2 分维度 95% Bootstrap 置信区间对比
          </h3>
          <p className="text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
            均值点与 Paired Bootstrap 95% CI 水平误差棒（10,000 次重采样）
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-3 text-[11px]">
          <span className="flex items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
            <span
              className="inline-block h-2 w-2 rounded-full"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            />
            G1 自主检索
          </span>
          <span className="flex items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
            <span
              className="inline-block h-2 w-2 rounded-full"
              style={{ backgroundColor: 'var(--accent-emerald-solid)' }}
            />
            G2 + Hybrid RAG
          </span>
        </div>
      </div>

      <div className="space-y-3.5">
        {comparisons.map((cmp) => {
          const maxBound =
            cmp.unit === 'ratio'
              ? 1
              : Math.max(1, cmp.g1_ci_high, cmp.g2_ci_high, cmp.g1_mean, cmp.g2_mean) * 1.12;

          const toX = (v: number) => Math.max(0, Math.min(100, (v / maxBound) * 100));
          const g1LowX = toX(cmp.g1_ci_low);
          const g1HighX = toX(cmp.g1_ci_high);
          const g1MeanX = toX(cmp.g1_mean);
          const g2LowX = toX(cmp.g2_ci_low);
          const g2HighX = toX(cmp.g2_ci_high);
          const g2MeanX = toX(cmp.g2_mean);

          const isLowerBetter = cmp.metric === 'avg_steps' || cmp.metric === 'avg_latency_ms';
          const deltaImproved = isLowerBetter ? cmp.delta_mean < 0 : cmp.delta_mean > 0;
          const deltaColor =
            cmp.delta_mean === 0
              ? 'var(--fg-muted)'
              : deltaImproved
                ? 'var(--accent-emerald-solid)'
                : 'var(--accent-amber-solid)';

          return (
            <div
              key={cmp.metric}
              className="rounded-[8px] px-3 py-2.5"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-subtle)',
              }}
            >
              <div className="mb-1.5 flex items-center justify-between gap-2 text-[11.5px]">
                <span className="font-medium" style={{ color: 'var(--fg-primary)' }}>
                  {cmp.label}
                </span>
                <div className="tabular-nums flex items-center gap-2 font-mono text-[11px]">
                  <span style={{ color: deltaColor }}>
                    Δ {formatMetricDelta(cmp.delta_mean, cmp.unit)}
                  </span>
                  <span style={{ color: 'var(--fg-placeholder)' }}>
                    p={cmp.p_value.toFixed(3)}
                  </span>
                </div>
              </div>

              <svg
                viewBox="0 0 360 44"
                className="h-[44px] w-full overflow-visible"
                role="img"
                aria-label={`${cmp.label} G1 vs G2 95% CI`}
              >
                {/* Reference grid ticks (0%, 25%, 50%, 75%, 100%) */}
                {[0, 25, 50, 75, 100].map((pct) => {
                  const x = 10 + (pct / 100) * 340;
                  return (
                    <line
                      key={pct}
                      x1={x}
                      y1={4}
                      x2={x}
                      y2={40}
                      stroke="var(--border-subtle)"
                      strokeWidth={1}
                    />
                  );
                })}

                {/* G1 Bar (top track y=14) */}
                <line
                  x1={10 + (g1LowX / 100) * 340}
                  y1={14}
                  x2={10 + (g1HighX / 100) * 340}
                  y2={14}
                  stroke="var(--accent-cobalt-solid)"
                  strokeWidth={2}
                  strokeOpacity={0.75}
                />
                <line
                  x1={10 + (g1LowX / 100) * 340}
                  y1={10}
                  x2={10 + (g1LowX / 100) * 340}
                  y2={18}
                  stroke="var(--accent-cobalt-solid)"
                  strokeWidth={1.5}
                />
                <line
                  x1={10 + (g1HighX / 100) * 340}
                  y1={10}
                  x2={10 + (g1HighX / 100) * 340}
                  y2={18}
                  stroke="var(--accent-cobalt-solid)"
                  strokeWidth={1.5}
                />
                <circle
                  cx={10 + (g1MeanX / 100) * 340}
                  cy={14}
                  r={4}
                  fill="var(--accent-cobalt-solid)"
                />

                {/* G2 Bar (bottom track y=30) */}
                <line
                  x1={10 + (g2LowX / 100) * 340}
                  y1={30}
                  x2={10 + (g2HighX / 100) * 340}
                  y2={30}
                  stroke="var(--accent-emerald-solid)"
                  strokeWidth={2}
                  strokeOpacity={0.85}
                />
                <line
                  x1={10 + (g2LowX / 100) * 340}
                  y1={26}
                  x2={10 + (g2LowX / 100) * 340}
                  y2={34}
                  stroke="var(--accent-emerald-solid)"
                  strokeWidth={1.5}
                />
                <line
                  x1={10 + (g2HighX / 100) * 340}
                  y1={26}
                  x2={10 + (g2HighX / 100) * 340}
                  y2={34}
                  stroke="var(--accent-emerald-solid)"
                  strokeWidth={1.5}
                />
                <circle
                  cx={10 + (g2MeanX / 100) * 340}
                  cy={30}
                  r={4}
                  fill="var(--accent-emerald-solid)"
                />
              </svg>

              <div className="tabular-nums mt-1 flex flex-wrap items-center justify-between gap-2 font-mono text-[10.5px]">
                <span style={{ color: 'var(--accent-cobalt-solid)' }}>
                  G1: {formatMetricValue(cmp.g1_mean, cmp.unit)} [{formatMetricValue(cmp.g1_ci_low, cmp.unit)},{' '}
                  {formatMetricValue(cmp.g1_ci_high, cmp.unit)}]
                </span>
                <span style={{ color: 'var(--accent-emerald-solid)' }}>
                  G2: {formatMetricValue(cmp.g2_mean, cmp.unit)} [{formatMetricValue(cmp.g2_ci_low, cmp.unit)},{' '}
                  {formatMetricValue(cmp.g2_ci_high, cmp.unit)}]
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/**
 * Pure lightweight hand-crafted SVG Failure Attribution Stacked Bar Chart (§4.5 #3).
 */
export function FailureAttributionChart({
  attribution,
  numTasks,
}: {
  attribution: Record<string, EvalFailureBucketOut>;
  numTasks: number;
}) {
  const g1 = attribution.g1 ?? {
    unretrieved_gold: 0,
    reasoning_error: 0,
    step_exhausted: 0,
    total_failed: 0,
  };
  const g2 = attribution.g2 ?? {
    unretrieved_gold: 0,
    reasoning_error: 0,
    step_exhausted: 0,
    total_failed: 0,
  };

  const denom = Math.max(1, numTasks);
  const arms = [
    { id: 'G1 (纯自主检索)', bucket: g1 },
    { id: 'G2 (自主检索 + Hybrid RAG)', bucket: g2 },
  ];

  const buckets = [
    { key: 'unretrieved_gold' as const, label: '未召回 Gold Doc', color: 'var(--accent-amber-solid)' },
    { key: 'reasoning_error' as const, label: '已召回但推理判别错', color: 'var(--accent-iris-solid)' },
    { key: 'step_exhausted' as const, label: '触及步数上限耗尽', color: 'var(--accent-coral-solid)' },
  ];

  return (
    <div
      data-testid="eval-attribution-chart"
      className="optical-card flex flex-col justify-between rounded-[12px] p-4"
    >
      <div>
        <h3 className="text-[13.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
          错题三大失败归因分布（G1 vs G2）
        </h3>
        <p className="mt-0.5 text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
          按全集 {numTasks} 题拆分检索缺失、推理失误与步数耗尽的消长变化
        </p>

        {/* Legend */}
        <div className="mt-3 flex flex-wrap gap-3 text-[11px]">
          {buckets.map((b) => (
            <span key={b.key} className="flex items-center gap-1.5" style={{ color: 'var(--fg-secondary)' }}>
              <span className="inline-block h-2.5 w-2.5 rounded-[3px]" style={{ backgroundColor: b.color }} />
              {b.label}
            </span>
          ))}
        </div>

        {/* Stacked SVG Bars */}
        <div className="mt-4 space-y-4">
          {arms.map((arm) => {
            const totalFail = arm.bucket.total_failed;
            const passed = Math.max(0, numTasks - totalFail);
            let cursor = 0;

            const segs = buckets.map((b) => {
              const count = arm.bucket[b.key];
              const w = (count / denom) * 340;
              const x = cursor;
              cursor += w;
              return { ...b, count, x, w };
            });

            return (
              <div
                key={arm.id}
                className="rounded-[8px] p-3"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                }}
              >
                <div className="mb-2 flex items-center justify-between text-[12px]">
                  <span className="font-medium" style={{ color: 'var(--fg-primary)' }}>
                    {arm.id}
                  </span>
                  <span className="tabular-nums font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                    失败 {totalFail} / {numTasks} · 通过 {passed}
                  </span>
                </div>

                <svg viewBox="0 0 340 22" className="h-[22px] w-full" role="img" aria-label={arm.id}>
                  <rect
                    x={0}
                    y={3}
                    width={340}
                    height={16}
                    rx={6}
                    fill="var(--bg-tonal-3)"
                  />
                  {totalFail === 0 ? (
                    <rect
                      x={0}
                      y={3}
                      width={340}
                      height={16}
                      rx={6}
                      fill="var(--accent-emerald-soft)"
                      stroke="var(--accent-emerald-border)"
                      strokeWidth={1}
                    />
                  ) : (
                    segs.map(
                      (seg) =>
                        seg.w > 0 && (
                          <rect
                            key={seg.key}
                            x={seg.x}
                            y={3}
                            width={seg.w}
                            height={16}
                            rx={seg.x === 0 ? 5 : 0}
                            fill={seg.color}
                          />
                        ),
                    )
                  )}
                </svg>

                <div className="tabular-nums mt-2 grid grid-cols-3 gap-2 font-mono text-[11px]">
                  {buckets.map((b) => (
                    <div key={b.key} className="flex items-center justify-between rounded px-1.5 py-0.5" style={{ backgroundColor: 'var(--bg-tonal-2)' }}>
                      <span className="truncate text-[10px]" style={{ color: 'var(--fg-muted)' }}>
                        {b.key === 'unretrieved_gold'
                          ? '未召回'
                          : b.key === 'reasoning_error'
                            ? '推理错'
                            : '步数尽'}
                      </span>
                      <span style={{ color: b.color }}>{arm.bucket[b.key]}</span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      <div
        className="mt-4 rounded-[8px] px-3 py-2 text-[11.5px]"
        style={{
          backgroundColor: 'var(--bg-tonal-0)',
          border: '1px solid var(--border-subtle)',
          color: 'var(--fg-muted)',
        }}
      >
        归因判定规则：未命中任何 Gold Doc → <code className="font-mono">unretrieved_gold</code>；命中但答案判错 →{' '}
        <code className="font-mono">reasoning_error</code>；触及 <code className="font-mono">max_steps</code> →{' '}
        <code className="font-mono">step_exhausted</code>。
      </div>
    </div>
  );
}
