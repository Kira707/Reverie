/**
 * Single-rAF frame batcher with 100ms background-tab fallback and stick-to-bottom helper.
 * Decouples high-frequency SSE network reads from React re-renders to eliminate layout thrashing.
 */

export interface ScrollMetrics {
  scrollHeight: number;
  scrollTop: number;
  clientHeight: number;
}

export const STICK_TO_BOTTOM_THRESHOLD_PX = 80;

/**
 * Pure stick-to-bottom check: call once BEFORE committing DOM updates to avoid forced reflows.
 */
export function isNearBottom(
  metrics: ScrollMetrics,
  thresholdPx: number = STICK_TO_BOTTOM_THRESHOLD_PX,
): boolean {
  return metrics.scrollHeight - metrics.scrollTop - metrics.clientHeight < thresholdPx;
}

export class StreamBatcher<T> {
  private pending: T[] = [];
  private rafId: number | null = null;
  private timerId: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private readonly onFlush: (batch: T[]) => void;
  private readonly backgroundDelayMs: number;

  constructor(onFlush: (batch: T[]) => void, backgroundDelayMs = 100) {
    this.onFlush = onFlush;
    this.backgroundDelayMs = backgroundDelayMs;
  }

  push(item: T): void {
    if (this.disposed) return;
    this.pending.push(item);
    this.schedule();
  }

  pushMany(items: readonly T[]): void {
    if (this.disposed || items.length === 0) return;
    for (const item of items) {
      this.pending.push(item);
    }
    this.schedule();
  }

  private schedule(): void {
    if (this.rafId !== null || this.timerId !== null) return;

    const canUseRaf =
      typeof window !== 'undefined' &&
      typeof window.requestAnimationFrame === 'function' &&
      (typeof document === 'undefined' || !document.hidden);

    if (canUseRaf) {
      this.rafId = window.requestAnimationFrame(() => {
        this.rafId = null;
        this.flush();
      });
    } else {
      this.timerId = setTimeout(() => {
        this.timerId = null;
        this.flush();
      }, this.backgroundDelayMs);
    }
  }

  flush(): void {
    if (this.pending.length === 0) return;
    const batch = this.pending;
    this.pending = [];
    this.onFlush(batch);
  }

  flushNow(): void {
    this.cancelPendingTimer();
    this.flush();
  }

  dispose(): void {
    this.disposed = true;
    this.cancelPendingTimer();
    this.pending = [];
  }

  private cancelPendingTimer(): void {
    if (this.rafId !== null && typeof window !== 'undefined') {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this.timerId !== null) {
      clearTimeout(this.timerId);
      this.timerId = null;
    }
  }
}
