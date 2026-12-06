import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronsDownUp, Search } from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import type { RenderTurn } from '@/types/ui';

interface NavigatorRailProps {
  turns: RenderTurn[];
  activeTurnSeq: number | null;
  onJumpToTurn: (userSeq: number) => void;
}

/**
 * 16px slim conversation navigator rail anchored to the inner left edge of CenterStage (§4.2 #2).
 * - Tick marks per non-synthetic user turn (active elongated to 18px, error coral, approval amber)
 * - 160ms hover opens 260px glass outline popover with keyword filter + bulk collapse tool cards
 * - Global Alt + ArrowUp / ArrowDown jumps between adjacent turns when not editing text
 */
export function NavigatorRail({ turns, activeTurnSeq, onJumpToTurn }: NavigatorRailProps) {
  const { collapseAllTools } = useUiStore();
  const [popoverOpen, setPopoverOpen] = useState(false);
  const [filter, setFilter] = useState('');
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const leaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const userTurns = useMemo(
    () => turns.filter((t) => t.userSeq >= 0 && !t.isSynthetic),
    [turns],
  );

  const filteredTurns = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return userTurns;
    return userTurns.filter((t) => t.userContent.toLowerCase().includes(q));
  }, [userTurns, filter]);

  // Global Alt + ArrowUp / ArrowDown turn navigation outside editable inputs
  useEffect(() => {
    if (userTurns.length === 0) return;

    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'select' ||
        target?.isContentEditable
      ) {
        return;
      }

      e.preventDefault();
      const curIdx = userTurns.findIndex((t) => t.userSeq === activeTurnSeq);
      const baseIdx = curIdx >= 0 ? curIdx : userTurns.length - 1;
      const nextIdx =
        e.key === 'ArrowUp'
          ? Math.max(0, baseIdx - 1)
          : Math.min(userTurns.length - 1, baseIdx + 1);
      const targetTurn = userTurns[nextIdx];
      if (targetTurn) {
        onJumpToTurn(targetTurn.userSeq);
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [userTurns, activeTurnSeq, onJumpToTurn]);

  useEffect(() => {
    return () => {
      if (hoverTimerRef.current !== null) clearTimeout(hoverTimerRef.current);
      if (leaveTimerRef.current !== null) clearTimeout(leaveTimerRef.current);
    };
  }, []);

  if (userTurns.length === 0) return null;

  const handleMouseEnter = () => {
    if (leaveTimerRef.current !== null) {
      clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
    if (popoverOpen) return;
    hoverTimerRef.current = setTimeout(() => setPopoverOpen(true), 160);
  };

  const handleMouseLeave = () => {
    if (hoverTimerRef.current !== null) {
      clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    leaveTimerRef.current = setTimeout(() => setPopoverOpen(false), 180);
  };

  return (
    <div
      data-testid="navigator-rail"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      className="absolute inset-y-0 left-0 z-20 hidden w-7 flex-col items-center justify-center sm:flex"
    >
      {/* Tick Track */}
      <div className="flex max-h-[70%] flex-col items-center overflow-y-auto [scrollbar-width:none]">
        {userTurns.slice(-36).map((t, idx) => {
          const isActive = t.userSeq === activeTurnSeq;
          const hasError = t.errors.length > 0;
          const hasApproval = t.steps.some((s) =>
            s.toolCalls.some((tc) => tc.status === 'awaiting_approval'),
          );

          const bgColor = hasApproval
            ? 'var(--accent-amber-solid)'
            : hasError
              ? 'var(--accent-coral-solid)'
              : isActive
                ? 'var(--mode-accent)'
                : 'var(--border-strong)';

          return (
            <button
              key={t.id}
              type="button"
              onClick={() => onJumpToTurn(t.userSeq)}
              title={`#${idx + 1}: ${t.userContent.slice(0, 60)}`}
              aria-label={`跳转到第 ${idx + 1} 轮提问`}
              className="grid h-7 w-7 shrink-0 place-items-center rounded-[6px] hover:bg-[var(--hover-wash)]"
            >
              <span
                className="w-[3px] rounded-full transition-[height,background-color]"
                style={{ height: isActive ? '18px' : '8px', backgroundColor: bgColor }}
              />
            </button>
          );
        })}
      </div>

      {/* 260px Glass Questions Outline Popover */}
      {popoverOpen && (
        <div
          data-testid="navigator-outline-popover"
          className="optical-popover absolute left-8 top-1/2 z-30 flex max-h-[68%] w-[260px] -translate-y-1/2 flex-col overflow-hidden rounded-[12px] p-2.5"
        >
          <div className="mb-2 flex items-center justify-between gap-2 px-0.5">
            <span className="text-[11.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
              提问大纲 ({userTurns.length})
            </span>
            <span className="font-mono text-[10px]" style={{ color: 'var(--fg-placeholder)' }}>
              Alt+↑/↓
            </span>
          </div>

          <div
            className="mb-2 flex h-[26px] items-center gap-1.5 rounded-[6px] px-2"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-subtle)',
            }}
          >
            <Search size={11} style={{ color: 'var(--fg-placeholder)' }} />
            <input
              type="text"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="筛选提问关键词…"
              className="w-full bg-transparent text-[11.5px] outline-none placeholder:text-[var(--fg-placeholder)]"
            />
          </div>

          <button
            type="button"
            onClick={collapseAllTools}
            className="mb-2 flex h-[26px] w-full items-center justify-center gap-1.5 rounded-[6px] text-[11px] font-medium transition-colors hover:bg-[var(--bg-tonal-4)]"
            style={{
              backgroundColor: 'var(--bg-tonal-3)',
              border: '1px solid var(--border-subtle)',
              color: 'var(--fg-secondary)',
            }}
          >
            <ChevronsDownUp size={12} />
            <span>一键折叠全部中间工具步骤</span>
          </button>

          <div className="rev-scroll flex-1 space-y-0.5 overflow-y-auto">
            {filteredTurns.length === 0 ? (
              <div className="py-4 text-center text-[11.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                无匹配提问
              </div>
            ) : (
              filteredTurns.map((t) => {
                const turnNum = userTurns.findIndex((x) => x.id === t.id) + 1;
                const isActive = t.userSeq === activeTurnSeq;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => {
                      onJumpToTurn(t.userSeq);
                      setPopoverOpen(false);
                    }}
                    className="flex w-full items-start gap-2 rounded-[6px] px-2 py-1.5 text-left text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor: isActive ? 'var(--bg-tonal-4)' : undefined,
                      color: isActive ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                    }}
                  >
                    <span
                      className="tabular-nums shrink-0 font-mono text-[10.5px]"
                      style={{ color: isActive ? 'var(--mode-accent)' : 'var(--fg-placeholder)' }}
                    >
                      #{turnNum}
                    </span>
                    <span className="line-clamp-2 leading-snug">{t.userContent}</span>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
