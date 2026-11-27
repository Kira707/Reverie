import { useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Lock,
  Package,
  RefreshCw,
  ShieldCheck,
  Zap,
} from 'lucide-react';
import { formatCompactTokens, formatCostUsd } from '@/core/eventProjector';
import type { PromptBlockOut, StructuredPromptViewOut } from '@/types/api';

const ORPHAN_PLACEHOLDER = '[未完成：调用已中断]';
const PRUNED_PLACEHOLDER = '[已折叠：早期工具输出已压缩]';

interface CategoryStyle {
  label: string;
  color: string;
  soft: string;
  border: string;
}

function getCategoryStyle(category: string): CategoryStyle {
  switch (category) {
    case 'system_core':
      return {
        label: 'System Core',
        color: 'var(--accent-cobalt-solid)',
        soft: 'var(--accent-cobalt-soft)',
        border: 'var(--accent-cobalt-border)',
      };
    case 'tools_schema':
      return {
        label: 'Tools Schema',
        color: '#3B82F6',
        soft: 'var(--accent-cobalt-soft)',
        border: 'var(--accent-cobalt-border)',
      };
    case 'skills_catalogue':
      return {
        label: 'Skills L1',
        color: 'var(--accent-iris-solid)',
        soft: 'var(--accent-iris-soft)',
        border: 'var(--accent-iris-border)',
      };
    case 'compaction_summary':
      return {
        label: 'Compaction',
        color: 'var(--accent-amber-solid)',
        soft: 'var(--accent-amber-soft)',
        border: 'var(--accent-amber-border)',
      };
    case 'tail_injection':
      return {
        label: 'Tail Injection',
        color: 'var(--accent-emerald-solid)',
        soft: 'var(--accent-emerald-soft)',
        border: 'var(--accent-emerald-border)',
      };
    default:
      return {
        label: 'Conversation',
        color: 'var(--fg-muted)',
        soft: 'var(--bg-tonal-4)',
        border: 'var(--border-card)',
      };
  }
}

function PromptBlockCard({ block }: { block: PromptBlockOut }) {
  const [expanded, setExpanded] = useState(false);
  const style = getCategoryStyle(block.category);

  const isPruned = block.role === 'tool' && block.content.includes(PRUNED_PLACEHOLDER);
  const isOrphanGuarded = block.role === 'tool' && block.content.includes(ORPHAN_PLACEHOLDER);

  return (
    <div
      className="optical-card overflow-hidden rounded-[10px]"
      style={{
        borderColor: block.category === 'tail_injection' ? 'var(--accent-emerald-border)' : undefined,
      }}
    >
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-[var(--hover-wash)]"
      >
        <span style={{ color: 'var(--fg-muted)' }}>
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>

        <span
          className="h-2 w-2 shrink-0 rounded-full"
          style={{ backgroundColor: style.color }}
        />

        {block.cached_prefix && (
          <Lock size={11} className="shrink-0" style={{ color: 'var(--accent-cobalt-solid)' }} />
        )}
        {block.category === 'compaction_summary' && (
          <Package size={11} className="shrink-0" style={{ color: 'var(--accent-amber-solid)' }} />
        )}
        {block.category === 'tail_injection' && (
          <Zap size={11} className="shrink-0" style={{ color: 'var(--accent-emerald-solid)' }} />
        )}

        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[12px] font-medium" style={{ color: 'var(--fg-primary)' }}>
              {block.label}
            </span>
            <span
              className="rounded-[4px] px-1 py-0.5 font-mono text-[10px] leading-none"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                color: 'var(--fg-muted)',
              }}
            >
              {block.role}
            </span>
          </div>
          {block.category === 'tail_injection' && (
            <div className="text-[10.5px]" style={{ color: 'var(--accent-emerald-solid)' }}>
              尾部追加 · 未污染头部缓存
            </div>
          )}
        </div>

        {isPruned && (
          <span
            className="shrink-0 rounded-[4px] px-1.5 py-0.5 font-mono text-[10px]"
            style={{
              backgroundColor: 'var(--accent-amber-soft)',
              border: '1px solid var(--accent-amber-border)',
              color: 'var(--accent-amber-solid)',
            }}
          >
            L1 Pruned
          </span>
        )}
        {isOrphanGuarded && (
          <span
            className="shrink-0 rounded-[4px] px-1.5 py-0.5 font-mono text-[10px]"
            style={{
              backgroundColor: 'var(--accent-coral-soft)',
              border: '1px solid var(--accent-coral-border)',
              color: 'var(--accent-coral-solid)',
            }}
          >
            Orphan Guarded
          </span>
        )}

        <span
          className="tabular-nums shrink-0 font-mono text-[11px]"
          style={{ color: 'var(--fg-muted)' }}
        >
          {formatCompactTokens(block.estimated_tokens)} tok
        </span>
      </button>

      {expanded && (
        <div
          className="px-3 py-2.5"
          style={{ borderTop: '1px solid var(--border-subtle)' }}
        >
          {block.seq_range && (
            <div className="tabular-nums mb-1.5 font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
              seq range: #{block.seq_range[0]}
              {block.seq_range[1] !== block.seq_range[0] ? ` .. #${block.seq_range[1]}` : ''}
            </div>
          )}
          <pre
            className="rev-scroll font-mono-code max-h-[260px] overflow-auto whitespace-pre-wrap break-words rounded-[6px] p-2.5"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-subtle)',
              color: 'var(--fg-secondary)',
            }}
          >
            {block.content}
          </pre>
        </div>
      )}
    </div>
  );
}

interface PromptBlocksTabProps {
  promptView: StructuredPromptViewOut | null;
  loading: boolean;
  cumulativeCostUsd: number;
  onRefresh: () => void;
}

export function PromptBlocksTab({
  promptView,
  loading,
  cumulativeCostUsd,
  onRefresh,
}: PromptBlocksTabProps) {
  const { prefixBlocks, dynamicBlocks, distribution } = useMemo(() => {
    const blocks = promptView?.blocks ?? [];
    const prefix = blocks.filter((b) => b.cached_prefix);
    const dynamic = blocks.filter((b) => !b.cached_prefix);

    const byCat = new Map<string, number>();
    for (const b of blocks) {
      byCat.set(b.category, (byCat.get(b.category) ?? 0) + b.estimated_tokens);
    }
    const total = Math.max(1, promptView?.total_estimated_tokens ?? 0);
    const dist = Array.from(byCat.entries()).map(([category, tokens]) => ({
      category,
      tokens,
      pct: (tokens / total) * 100,
      style: getCategoryStyle(category),
    }));

    return { prefixBlocks: prefix, dynamicBlocks: dynamic, distribution: dist };
  }, [promptView]);

  if (loading && !promptView) {
    return (
      <div className="flex h-full items-center justify-center text-[12px]" style={{ color: 'var(--fg-muted)' }}>
        正在计算 derive_messages() 结构化积木…
      </div>
    );
  }

  if (!promptView) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
        <span>尚无 Prompt 积木快照，发送首条消息后即可白盒检视。</span>
        <button
          type="button"
          onClick={onRefresh}
          className="rounded-[6px] px-2.5 py-1 text-[11.5px] hover:bg-[var(--hover-wash)]"
          style={{ border: '1px solid var(--border-card)', color: 'var(--fg-secondary)' }}
        >
          刷新视图
        </button>
      </div>
    );
  }

  const prefixPct =
    promptView.total_estimated_tokens > 0
      ? Math.round((promptView.cached_prefix_tokens / promptView.total_estimated_tokens) * 100)
      : 0;

  return (
    <div className="rev-scroll h-full space-y-3.5 overflow-y-auto p-3.5">
      {/* Top Overview Optical Card */}
      <div className="optical-card rounded-[10px] p-3.5">
        <div className="mb-2 flex items-center justify-between gap-2">
          <div
            className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium"
            style={{
              backgroundColor: 'var(--accent-cobalt-soft)',
              border: '1px solid var(--accent-cobalt-border)',
              color: 'var(--accent-cobalt-solid)',
            }}
          >
            <ShieldCheck size={12} />
            <span>Static Prefix Stability: 100% Locked</span>
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            title="刷新 Prompt 积木投影"
            className="rounded p-1 transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
            style={{ color: 'var(--fg-muted)' }}
          >
            <RefreshCw size={12} className={loading ? 'animate-rev-spin' : undefined} />
          </button>
        </div>

        {/* 10px Multi-color Segmented Distribution Bar */}
        <div
          className="flex h-[10px] w-full overflow-hidden rounded-full"
          style={{ backgroundColor: 'var(--bg-tonal-0)' }}
        >
          {distribution.map((seg) => (
            <div
              key={seg.category}
              title={`${seg.style.label}: ${seg.tokens.toLocaleString()} tok (${seg.pct.toFixed(1)}%)`}
              style={{
                width: `${Math.max(seg.pct, 1.5)}%`,
                backgroundColor: seg.style.color,
              }}
            />
          ))}
        </div>

        {/* Legend + Numeric Metrics */}
        <div className="mt-2.5 grid grid-cols-3 gap-2 text-[11px]">
          <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
            <div style={{ color: 'var(--fg-placeholder)' }}>Prefix 冻结</div>
            <div className="tabular-nums mt-0.5 font-mono font-medium" style={{ color: 'var(--accent-cobalt-solid)' }}>
              {formatCompactTokens(promptView.cached_prefix_tokens)} ({prefixPct}%)
            </div>
          </div>
          <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
            <div style={{ color: 'var(--fg-placeholder)' }}>估算总 Token</div>
            <div className="tabular-nums mt-0.5 font-mono font-medium" style={{ color: 'var(--fg-primary)' }}>
              {formatCompactTokens(promptView.total_estimated_tokens)} /{' '}
              {formatCompactTokens(promptView.context_window)}
            </div>
          </div>
          <div className="rounded-[6px] px-2 py-1.5" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
            <div style={{ color: 'var(--fg-placeholder)' }}>累计计费</div>
            <div className="tabular-nums mt-0.5 font-mono font-medium" style={{ color: 'var(--accent-emerald-solid)' }}>
              {formatCostUsd(cumulativeCostUsd)}
            </div>
          </div>
        </div>
      </div>

      {/* Prefix Cache Frozen Zone (Light Cobalt Dashed Border) */}
      {prefixBlocks.length > 0 && (
        <div
          className="rounded-[12px] p-2.5"
          style={{
            border: '1px dashed var(--accent-cobalt-border)',
            backgroundColor: 'color-mix(in srgb, var(--accent-cobalt-soft) 45%, transparent)',
          }}
        >
          <div className="mb-2 flex items-center justify-between px-1">
            <span
              className="flex items-center gap-1.5 text-[11px] font-semibold"
              style={{ color: 'var(--accent-cobalt-solid)' }}
            >
              <Lock size={11} />
              <span>Prefix Cache 冻结区（跨轮字节级零漂移）</span>
            </span>
            <span className="tabular-nums font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
              {prefixBlocks.length} blocks
            </span>
          </div>
          <div className="space-y-2">
            {prefixBlocks.map((b) => (
              <PromptBlockCard key={b.id} block={b} />
            ))}
          </div>
        </div>
      )}

      {/* Dynamic Conversation, Compaction & Tail Injection Blocks */}
      {dynamicBlocks.length > 0 ? (
        <div className="space-y-2">
          <div className="px-1 text-[11px] font-medium" style={{ color: 'var(--fg-muted)' }}>
            活跃上下文投影序列（{dynamicBlocks.length} 块）
          </div>
          {dynamicBlocks.map((b) => (
            <PromptBlockCard key={b.id} block={b} />
          ))}
        </div>
      ) : (
        <div
          className="rounded-[10px] px-3 py-4 text-center text-[12px]"
          style={{
            backgroundColor: 'var(--bg-tonal-0)',
            border: '1px solid var(--border-subtle)',
            color: 'var(--fg-placeholder)',
          }}
        >
          当前尚无活跃对话消息，仅包含静态冻结前缀与工具契约。
        </div>
      )}
    </div>
  );
}
