import type { EdgeAuraState } from '@/types/ui';

interface EdgeAuraOverlayProps {
  state: EdgeAuraState;
}

const AURA_SHADOWS: Record<Exclude<EdgeAuraState, 'none'>, string> = {
  awaiting_approval: 'inset 0 0 28px -8px rgba(242, 184, 75, 0.22)',
  error: 'inset 0 0 28px -8px rgba(238, 96, 85, 0.20)',
  goal_completed: 'inset 0 0 28px -8px rgba(76, 195, 138, 0.18)',
};

/**
 * Pure static 0fps Edge Aura overlay on the center stage canvas.
 * Only transitions opacity (0 -> 1) on critical states without any continuous animation loop.
 */
export function EdgeAuraOverlay({ state }: EdgeAuraOverlayProps) {
  const active = state !== 'none';
  return (
    <div
      aria-hidden="true"
      data-edge-aura={state}
      className="pointer-events-none absolute inset-0 z-10 transition-opacity"
      style={{
        opacity: active ? 1 : 0,
        boxShadow: active ? AURA_SHADOWS[state] : 'none',
        transitionDuration: 'var(--dur-panel)',
        transitionTimingFunction: 'var(--ease-out-clean)',
      }}
    />
  );
}
