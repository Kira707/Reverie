import { afterEach, describe, expect, it, vi } from 'vitest';
import { subscribeUserEvents } from './userEvents';

describe('subscribeUserEvents bfcache lifecycle', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('aborts on pagehide and reconnects with resync on persisted pageshow', async () => {
    const listeners = new Map<string, Set<EventListener>>();
    const mockWindow = {
      addEventListener: vi.fn((type: string, cb: EventListener) => {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)!.add(cb);
      }),
      removeEventListener: vi.fn((type: string, cb: EventListener) => {
        listeners.get(type)?.delete(cb);
      }),
    };
    vi.stubGlobal('window', mockWindow);

    const activeSignals: AbortSignal[] = [];
    const fetchMock = vi.fn((_url: string, options?: RequestInit) => {
      const signal = options!.signal!;
      activeSignals.push(signal);
      return new Promise<Response>((_resolve, reject) => {
        signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const onResyncRequired = vi.fn();
    const dispose = subscribeUserEvents({ onResyncRequired });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(activeSignals.filter((s) => !s.aborted)).toHaveLength(1);

    // Simulate bfcache hide
    for (const cb of listeners.get('pagehide') ?? []) cb(new Event('pagehide'));
    expect(activeSignals[0]?.aborted).toBe(true);
    expect(activeSignals.filter((s) => !s.aborted)).toHaveLength(0);

    // Simulate bfcache restore (pageshow with persisted=true)
    const pageshowEvent = Object.assign(new Event('pageshow'), { persisted: true });
    for (const cb of listeners.get('pageshow') ?? []) cb(pageshowEvent);

    expect(onResyncRequired).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(activeSignals[1]?.aborted).toBe(false);
    expect(activeSignals.filter((s) => !s.aborted)).toHaveLength(1);

    // Permanent dispose stops reconnection
    dispose();
    expect(activeSignals[1]?.aborted).toBe(true);
    for (const cb of listeners.get('pageshow') ?? []) cb(pageshowEvent);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
