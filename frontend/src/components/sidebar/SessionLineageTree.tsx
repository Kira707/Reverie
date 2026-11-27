import { useMemo, useState } from 'react';
import {
  Bot,
  ChevronDown,
  ChevronRight,
  GitBranch,
  Loader2,
  MessageSquarePlus,
  Search,
  Trash2,
} from 'lucide-react';
import { formatCompactTokens } from '@/core/eventProjector';
import type { SessionOut } from '@/types/api';

interface SessionTreeNode {
  session: SessionOut;
  forks: SessionTreeNode[];
  subagents: SessionTreeNode[];
}

function buildLineageForest(sessions: readonly SessionOut[]): SessionTreeNode[] {
  const nodeMap = new Map<string, SessionTreeNode>();
  for (const s of sessions) {
    nodeMap.set(s.id, { session: s, forks: [], subagents: [] });
  }

  const roots: SessionTreeNode[] = [];
  for (const s of sessions) {
    const node = nodeMap.get(s.id);
    if (!node) continue;

    if (s.parent_id && nodeMap.has(s.parent_id)) {
      nodeMap.get(s.parent_id)!.subagents.push(node);
    } else if (s.forked_from_id && nodeMap.has(s.forked_from_id)) {
      nodeMap.get(s.forked_from_id)!.forks.push(node);
    } else {
      roots.push(node);
    }
  }

  return roots;
}

function StatusIndicator({ status }: { status: string }) {
  if (status === 'running') {
    return (
      <Loader2
        size={12}
        className="animate-rev-spin shrink-0"
        style={{ color: 'var(--mode-accent)' }}
      />
    );
  }
  if (status === 'awaiting_approval') {
    return (
      <span
        className="h-2 w-2 shrink-0 rounded-full"
        style={{ backgroundColor: 'var(--accent-amber-solid)' }}
        title="等待人工审批"
      />
    );
  }
  if (status === 'error') {
    return (
      <span
        className="h-2 w-2 shrink-0 rounded-full"
        style={{ backgroundColor: 'var(--accent-coral-solid)' }}
        title="运行异常"
      />
    );
  }
  return null;
}

interface SessionLineageTreeProps {
  sessions: SessionOut[];
  activeSessionId: string | null;
  searchQuery: string;
  loading: boolean;
  onSearchChange: (q: string) => void;
  onCreateSession: () => void;
  onSelectSession: (sessionId: string) => void;
  onDeleteSession: (sessionId: string) => void;
}

export function SessionLineageTree({
  sessions,
  activeSessionId,
  searchQuery,
  loading,
  onSearchChange,
  onCreateSession,
  onSelectSession,
  onDeleteSession,
}: SessionLineageTreeProps) {
  const [collapsedSubgroups, setCollapsedSubgroups] = useState<Record<string, boolean>>({});
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const forest = useMemo(() => buildLineageForest(sessions), [sessions]);

  const toggleSubgroup = (parentId: string) => {
    setCollapsedSubgroups((prev) => ({ ...prev, [parentId]: !prev[parentId] }));
  };

  const renderNode = (
    node: SessionTreeNode,
    kind: 'root' | 'fork' | 'subagent',
    depth: number,
  ) => {
    const { session, forks, subagents } = node;
    const isActive = session.id === activeSessionId;
    const isConfirming = confirmDeleteId === session.id;
    const subCollapsed = Boolean(collapsedSubgroups[session.id]);

    return (
      <div key={session.id} className="select-none">
        <div
          style={{ paddingLeft: depth > 0 ? `${depth * 16}px` : undefined }}
          className="relative"
        >
          {kind === 'fork' && (
            <span
              aria-hidden="true"
              className="pointer-events-none absolute top-0 flex items-center"
              style={{
                left: `${Math.max(4, depth * 16 - 12)}px`,
                height: '18px',
                width: '10px',
                borderLeft: '1px solid var(--border-strong)',
                borderBottom: '1px solid var(--border-strong)',
                borderBottomLeftRadius: '4px',
              }}
            />
          )}

          <div
            onClick={() => {
              setConfirmDeleteId(null);
              onSelectSession(session.id);
            }}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onSelectSession(session.id);
              }
            }}
            className="group flex h-[34px] cursor-pointer items-center gap-1.5 rounded-[6px] px-[10px] transition-colors"
            style={{
              backgroundColor: isActive ? 'var(--bg-tonal-4)' : 'transparent',
              boxShadow: isActive ? 'var(--bevel-specular)' : 'none',
              color: isActive ? 'var(--fg-primary)' : 'var(--fg-secondary)',
            }}
          >
            <StatusIndicator status={session.status} />

            {kind === 'fork' && (
              <span
                className="tabular-nums inline-flex shrink-0 items-center gap-0.5 rounded-[4px] px-1 py-0.5 font-mono text-[10px] leading-none"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-muted)',
                }}
              >
                <GitBranch size={9} />
                {session.forked_at_seq !== null ? `#${session.forked_at_seq}` : 'Fork'}
              </span>
            )}

            {kind === 'subagent' && (
              <Bot size={12} className="shrink-0" style={{ color: 'var(--accent-iris-solid)' }} />
            )}

            <span className="min-w-0 flex-1 truncate text-[12.5px]">
              {kind === 'subagent' && session.agent_role
                ? `${session.agent_role} · ${session.title}`
                : session.title}
            </span>

            {kind === 'subagent' && (session.step_count > 0 || session.total_tokens > 0) && (
              <span
                className="tabular-nums shrink-0 rounded-full px-1.5 py-0.5 font-mono text-[10px]"
                style={{
                  backgroundColor: 'var(--accent-iris-soft)',
                  color: 'var(--accent-iris-solid)',
                }}
              >
                {session.step_count}s · {formatCompactTokens(session.total_tokens)}
              </span>
            )}

            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                if (isConfirming) {
                  setConfirmDeleteId(null);
                  onDeleteSession(session.id);
                } else {
                  setConfirmDeleteId(session.id);
                }
              }}
              onBlur={() => {
                if (isConfirming) setConfirmDeleteId(null);
              }}
              title={isConfirming ? '再次点击确认删除' : '删除会话'}
              className="ml-0.5 shrink-0 rounded p-1 opacity-0 transition-opacity group-hover:opacity-100 hover:bg-[var(--hover-wash)]"
              style={{
                opacity: isConfirming ? 1 : undefined,
                color: isConfirming ? 'var(--accent-coral-solid)' : 'var(--fg-muted)',
              }}
            >
              <Trash2 size={12} />
            </button>
          </div>
        </div>

        {/* Forked Branches */}
        {forks.length > 0 && (
          <div className="mt-0.5 space-y-0.5">
            {forks.map((child) => renderNode(child, 'fork', depth + 1))}
          </div>
        )}

        {/* Collapsible Subagent Children */}
        {subagents.length > 0 && (
          <div className="mt-0.5" style={{ paddingLeft: `${(depth + 1) * 16}px` }}>
            <button
              type="button"
              onClick={() => toggleSubgroup(session.id)}
              className="flex items-center gap-1 py-0.5 text-[11px] transition-colors hover:text-[var(--fg-primary)]"
              style={{ color: 'var(--accent-iris-solid)' }}
            >
              {subCollapsed ? <ChevronRight size={11} /> : <ChevronDown size={11} />}
              <span>子代理 ({subagents.length})</span>
            </button>
            {!subCollapsed && (
              <div className="space-y-0.5">
                {subagents.map((child) => renderNode(child, 'subagent', 0))}
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* New Session + Search Bar */}
      <div className="space-y-2 px-3 py-2.5">
        <button
          type="button"
          onClick={onCreateSession}
          className="optical-card flex h-[32px] w-full items-center justify-center gap-1.5 rounded-[8px] text-[12.5px] font-medium transition-colors hover:bg-[var(--bg-tonal-4)]"
          style={{ color: 'var(--fg-primary)' }}
        >
          <MessageSquarePlus size={14} style={{ color: 'var(--mode-accent)' }} />
          <span>新建会话</span>
        </button>

        <div
          className="flex h-[28px] items-center gap-1.5 rounded-[6px] px-2"
          style={{
            backgroundColor: 'var(--bg-tonal-0)',
            border: '1px solid var(--border-subtle)',
          }}
        >
          <Search size={12} style={{ color: 'var(--fg-placeholder)' }} />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="过滤会话标题或提问…"
            className="w-full bg-transparent text-[12px] outline-none placeholder:text-[var(--fg-placeholder)]"
            style={{ color: 'var(--fg-primary)' }}
          />
        </div>
      </div>

      {/* Lineage List */}
      <div className="rev-scroll flex-1 overflow-y-auto px-2 pb-3">
        {loading && sessions.length === 0 ? (
          <div className="flex items-center justify-center py-8 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
            加载会话血缘树…
          </div>
        ) : forest.length === 0 ? (
          <div className="px-3 py-8 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
            {searchQuery ? '无匹配会话' : '点击上方按钮创建首个会话'}
          </div>
        ) : (
          <div className="space-y-0.5">
            {forest.map((node) => renderNode(node, 'root', 0))}
          </div>
        )}
      </div>
    </div>
  );
}
