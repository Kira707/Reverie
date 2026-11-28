import { describe, expect, it, vi } from 'vitest';
import {
  FEATHER_BUCKET_NAMES,
  FEATHER_MAX_RANGES,
  FEATHER_STEP_MS,
  StreamFeatherController,
  type FeatherRuntimeAdapter,
} from './streamFeather';

function makeMockAdapter(supported = true) {
  const store = new Map<string, Range[]>();
  const adapter: FeatherRuntimeAdapter = {
    isSupported: () => supported,
    createHighlight: (ranges) => ranges.slice(),
    registry: () => ({
      set: (name, hl) => store.set(name, hl as Range[]),
      delete: (name) => store.delete(name),
    }),
  };
  return { adapter, store };
}

describe('streamFeather (CSS.highlights 5-stage zero-DOM fade)', () => {
  it('progresses ranges across rev-stream-f0..f4 every 55ms and stops timer when drained', () => {
    vi.useFakeTimers();
    const { adapter, store } = makeMockAdapter(true);
    const ctrl = new StreamFeatherController(adapter, FEATHER_STEP_MS, FEATHER_MAX_RANGES);

    const fakeRange = {} as Range;
    ctrl.pushRange(fakeRange);

    expect(ctrl.activeRangeCount).toBe(1);
    expect(ctrl.isTimerRunning).toBe(true);
    expect(store.get(FEATHER_BUCKET_NAMES[0])).toHaveLength(1);

    // Advance 4 steps -> lands in rev-stream-f4
    vi.advanceTimersByTime(FEATHER_STEP_MS * 4);
    expect(store.get(FEATHER_BUCKET_NAMES[4])).toHaveLength(1);
    expect(ctrl.isTimerRunning).toBe(true);

    // Final 5th step (275ms) -> fully faded, timer stopped (0fps idle)
    vi.advanceTimersByTime(FEATHER_STEP_MS);
    expect(ctrl.activeRangeCount).toBe(0);
    expect(ctrl.isTimerRunning).toBe(false);
    expect(store.size).toBe(0);

    vi.useRealTimers();
  });

  it('caps concurrent active ranges strictly at 32 and degrades silently when unsupported', () => {
    vi.useFakeTimers();
    const { adapter } = makeMockAdapter(true);
    const ctrl = new StreamFeatherController(adapter, FEATHER_STEP_MS, 32);

    for (let i = 0; i < 60; i += 1) {
      ctrl.pushRange({} as Range);
    }
    expect(ctrl.activeRangeCount).toBe(32);
    ctrl.clear();
    expect(ctrl.activeRangeCount).toBe(0);
    expect(ctrl.isTimerRunning).toBe(false);

    const { adapter: unsupported } = makeMockAdapter(false);
    const fallbackCtrl = new StreamFeatherController(unsupported);
    fallbackCtrl.pushRange({} as Range);
    expect(fallbackCtrl.activeRangeCount).toBe(0);
    expect(fallbackCtrl.isTimerRunning).toBe(false);

    vi.useRealTimers();
  });
});
