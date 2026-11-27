import { describe, expect, it, vi } from 'vitest';
import { isNearBottom, StreamBatcher } from './streamBatcher';

describe('streamBatcher', () => {
  it('merges burst pushes into a single flush callback', () => {
    vi.useFakeTimers();
    const batches: number[][] = [];
    const batcher = new StreamBatcher<number>((batch) => batches.push(batch), 100);

    batcher.push(1);
    batcher.push(2);
    batcher.pushMany([3, 4]);
    expect(batches).toHaveLength(0);

    vi.advanceTimersByTime(100);
    expect(batches).toEqual([[1, 2, 3, 4]]);

    batcher.dispose();
    vi.useRealTimers();
  });

  it('computes stick-to-bottom accurately with < 80px threshold', () => {
    expect(isNearBottom({ scrollHeight: 1000, scrollTop: 521, clientHeight: 400 })).toBe(true);
    expect(isNearBottom({ scrollHeight: 1000, scrollTop: 520, clientHeight: 400 })).toBe(false);
    expect(isNearBottom({ scrollHeight: 400, scrollTop: 0, clientHeight: 400 })).toBe(true);
  });
});
