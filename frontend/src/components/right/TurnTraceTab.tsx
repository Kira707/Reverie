import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Loader2, RotateCw, Wrench } from 'lucide-react';
import { getTurnTraceApi, listSessionTurnsApi } from '@/api/client';
import { SourceBadge } from '@/components/common/SourceBadge';
import { formatCompactTokens } from '@/core/eventProjector';
import { useSessionStore } from '@/stores/sessionStore';
import type { PromptTrustLevel, TurnSummaryOut, TurnTraceOut } from '@/types/api';

const TRUST_LABELS: Record<PromptTrustLevel, string> = {
  system_core: '静态系统指令',
  runtime_control: '运行时状态',
  user_direct: '用户输入',
  delegated_instruction: '受托指令',
  external_data: '外部证据',
  generated_summary: '生成摘要',
  tool_result: '工具观测',
};

interface TurnTraceTabProps {
  sessionId: string | null;
  initialTurnIndex?: number;
  contextRevision?: number;
}

/**
 * On-demand Single-Turn Request Trace Tab (Dynamic Right Tab 2):
 * - Plain text summary at top: 本轮 Token 消耗 · 缓存命中率 · 本轮消费
 * - Single ordered flat block list: pale blue tint = cache_hit, pale gray tint = miss.
 * - Zero progress bars, zero obscure internal cache terminology.
 */
export function TurnTraceTab({ sessionId, initialTurnIndex, contextRevision }: TurnTraceTabProps) {
  const [turns, setTurns] = useState<TurnSummaryOut[]>([]);
  const [selectedTurn, setSelectedTurn] = useState<number | null>(initialTurnIndex ?? null);
  const [trace, setTrace] = useState<TurnTraceOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [expandedBlockIds, setExpandedBlockIds] = useState<Record<string, boolean>>({});
  const [toolsExpanded, setToolsExpanded] = useState(false);
  const request = useRef(0);
  const selectedHistory = useRef<number | undefined>(undefined);
  const isStreaming = useSessionStore((s) => s.activeSessionId === sessionId && s.isStreaming);

  const loadTurnTrace = useCallback(async (sid: string, idx: number) => {
    const id = ++request.current;
    setLoading(true);
    try {
      const data = await getTurnTraceApi(sid, idx);
      if (id === request.current) setTrace(data);
    } catch {
      if (id === request.current) setTrace(null);
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, []);

  const refresh = useCallback(async () => {
    const id = ++request.current;
    if (!sessionId) {
      setTurns([]);
      setTrace(null);
      return;
    }
    setLoading(true);
    try {
      const list = await listSessionTurnsApi(sessionId);
      if (id !== request.current) return;
      setTurns(list);
      if (list.length === 0) {
        setSelectedTurn(null);
        setTrace(null);
        return;
      }
      const preferred = selectedHistory.current ?? initialTurnIndex;
      const targetIdx =
        preferred !== undefined && list.some((t) => t.turn_index === preferred)
          ? preferred
          : list[list.length - 1]!.turn_index;
      setSelectedTurn(targetIdx);
      const data = await getTurnTraceApi(sessionId, targetIdx);
      if (id === request.current) setTrace(data);
    } catch {
      if (id === request.current) setTrace(null);
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [sessionId, initialTurnIndex]);

  useEffect(() => {
    selectedHistory.current = undefined;
  }, [sessionId, initialTurnIndex]);

  useEffect(() => {
    if (!isStreaming) void refresh();
    return () => { request.current += 1; };
  }, [refresh, isStreaming, contextRevision]);

  if (!sessionId) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-[13px]" style={{ color: 'var(--fg-muted)' }}>
        发送消息后可在此查看单轮请求明细
      </div>
    );
  }

  return (
    <div data-testid="turn-trace-tab" className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Clean Plain-Text Summary Header */}
      <div
        className="shrink-0 space-y-2 px-4 py-3"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="flex items-center justify-between gap-2">
          {turns.length > 0 ? (
            <select
              aria-label="选择对话轮次"
              aria-describedby="turn-trace-snapshot-description"
              value={selectedTurn ?? ''}
              onChange={(e) => {
                const idx = Number.parseInt(e.target.value, 10);
                selectedHistory.current = idx;
                setSelectedTurn(idx);
                if (sessionId && !Number.isNaN(idx)) {
                  void loadTurnTrace(sessionId, idx);
                }
              }}
              className="h-8 min-w-0 max-w-[260px] truncate rounded-[8px] px-2.5 text-[12.5px] outline-none"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                color: 'var(--fg-primary)',
              }}
            >
              {turns.map((t) => (
                <option key={t.turn_index} value={t.turn_index}>
                  第 {t.turn_index + 1} 轮 · {t.user_preview.slice(0, 24) || '对话'}
                </option>
              ))}
            </select>
          ) : (
            <span className="text-[13px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
              请求明细
            </span>
          )}

          <button
            type="button"
            onClick={() => void refresh()}
            title="刷新请求明细"
            className="flex h-7 w-7 items-center justify-center rounded-[7px] hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            <RotateCw size={13} className={loading ? 'animate-rev-spin' : ''} />
          </button>
        </div>

        <p id="turn-trace-snapshot-description" className="text-[11.5px] text-[var(--fg-muted)]">
          当轮送模的上下文快照
        </p>

        {trace && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
            <span>
              本轮消耗{' '}
              <strong className="tabular-nums font-medium" style={{ color: 'var(--fg-primary)' }}>
                {formatCompactTokens(trace.total_tokens)} tokens
              </strong>
            </span>
            <span>
              缓存命中率{' '}
              <strong
                className="tabular-nums font-medium"
                style={{ color: 'var(--accent-cobalt-solid)' }}
              >
                {Math.round(trace.cache_hit_rate * 100)}%
              </strong>
            </span>
            <span>
              本轮消费{' '}
              <strong className="tabular-nums font-medium" style={{ color: 'var(--fg-primary)' }}>
                ${trace.cost_usd.toFixed(5)}
              </strong>
            </span>
          </div>
        )}
      </div>

      {/* Single Flat Ordered Request Trace List */}
      <div className="rev-scroll min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {loading && !trace ? (
          <div className="flex items-center justify-center gap-2 py-12 text-[13px]" style={{ color: 'var(--fg-muted)' }}>
            <Loader2 size={14} className="animate-rev-spin" />
            <span>加载本轮明细…</span>
          </div>
        ) : !trace || trace.blocks.length === 0 ? (
          <div className="py-12 text-center text-[13px]" style={{ color: 'var(--fg-muted)' }}>
            当前轮次暂无请求轨迹记录
          </div>
        ) : (
          <div className="space-y-2">
            {/* Effective Tools Schema Snapshot Card */}
            <div
              data-testid="turn-trace-tools-snapshot"
              data-schema-status={trace.schema_status}
              className="overflow-hidden rounded-[10px]"
              style={{
                backgroundColor: 'var(--bg-rail)',
                border: '1px solid var(--border-subtle)',
              }}
            >
              <button
                type="button"
                onClick={() => setToolsExpanded((v) => !v)}
                className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-[12px]"
              >
                <span className="flex items-center gap-1.5 font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  <Wrench size={12} style={{ color: 'var(--fg-muted)' }} />
                  <span>本轮工具快照</span>
                </span>
                <span className="flex items-center gap-1.5 text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                  {trace.schema_status === 'available' ? (
                    <span className="tabular-nums">
                      共 {trace.effective_tools.length} 个可用工具
                    </span>
                  ) : (
                    <span>历史轮次未记录工具快照</span>
                  )}
                  {trace.schema_status === 'available' &&
                    (toolsExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />)}
                </span>
              </button>

              {toolsExpanded && trace.schema_status === 'available' && (
                <div
                  className="flex flex-wrap gap-1.5 px-3 pb-2.5 pt-1"
                  style={{ borderTop: '1px solid var(--border-subtle)' }}
                >
                  {trace.effective_tools.length === 0 ? (
                    <span className="text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                      本轮无挂载工具
                    </span>
                  ) : (
                    trace.effective_tools.map((tool, idx) => {
                      const name =
                        typeof tool.name === 'string'
                          ? tool.name
                          : typeof (tool.function as Record<string, unknown> | undefined)?.name ===
                              'string'
                            ? String((tool.function as Record<string, unknown>).name)
                            : `tool_${idx}`;
                      return (
                        <span
                          key={`${name}-${idx}`}
                          className="rounded-full px-2 py-0.5 font-mono text-[11px]"
                          style={{
                            backgroundColor: 'var(--bg-surface)',
                            color: 'var(--fg-primary)',
                            border: '1px solid var(--border-subtle)',
                          }}
                        >
                          {name}
                        </span>
                      );
                    })
                  )}
                </div>
              )}
            </div>

            {trace.blocks.map((block) => {
              const isOpen = Boolean(expandedBlockIds[block.id]);
              return (
                <div
                  key={block.id}
                  data-context-source={block.context_source ?? undefined}
                  data-cache-hit={block.cache_hit ? 'true' : 'false'}
                  className="overflow-hidden rounded-[10px] transition-colors"
                  style={{
                    backgroundColor: block.cache_hit
                      ? 'var(--accent-cobalt-soft)'
                      : 'var(--bg-subtle)',
                  }}
                >
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedBlockIds((prev) => ({ ...prev, [block.id]: !prev[block.id] }))
                    }
                    className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-[12.5px]"
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                      <span style={{ color: 'var(--fg-muted)' }}>
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                      </span>
                      <span
                        className="truncate font-medium"
                        style={{ color: 'var(--fg-primary)' }}
                      >
                        {block.context_source === 'workspace_instruction' ? `工作区规范 · ${block.context_key}`
                          : block.context_source === 'memory' ? `记忆 · v${block.context_version}` : block.title}
                      </span>
                      {block.context_source === 'workspace_instruction' && block.context_version && (
                        <span className="text-[11px] text-[var(--fg-muted)]"
                          title={String(block.context_version)}>{String(block.context_version).slice(0, 8)}</span>
                      )}
                      {block.source && block.trust_level === 'external_data' ? (
                        <SourceBadge source={block.source} />
                      ) : block.trust_level ? (
                        <span data-trust-level={block.trust_level} className="text-[11px] text-[var(--fg-muted)]">
                          {TRUST_LABELS[block.trust_level]}
                        </span>
                      ) : null}
                    </div>

                    <div className="flex shrink-0 items-center gap-2 text-[11.5px]">
                      <span
                        style={{
                          color: block.cache_hit
                            ? 'var(--accent-cobalt-solid)'
                            : 'var(--fg-muted)',
                        }}
                      >
                        {block.cache_hit ? '缓存命中' : '未命中'}
                      </span>
                      <span className="tabular-nums" style={{ color: 'var(--fg-muted)' }}>
                        {formatCompactTokens(block.estimated_tokens)}
                      </span>
                    </div>
                  </button>

                  {isOpen && (
                    <div className="px-3 pb-3 pt-1">
                      <pre
                        className="rev-scroll font-mono-code max-h-[260px] overflow-auto whitespace-pre-wrap break-words rounded-[8px] p-2.5 text-[11.5px]"
                        style={{
                          backgroundColor: 'var(--bg-surface)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        {block.content}
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
