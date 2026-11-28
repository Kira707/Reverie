/**
 * Zero-DOM-node 5-stage streaming ink feathering powered by native CSS.highlights.
 * Aligns with src/styles/highlights.css (::highlight(rev-stream-f0..f4)).
 *
 * Guarantees:
 * - Zero <span> wrapper nodes injected into the DOM.
 * - At most 32 active Ranges tracked concurrently.
 * - 55ms step progression (275ms total fade); timer stops immediately when idle (0fps).
 * - Silent no-op fallback when CSS.highlights is unavailable.
 */

export const FEATHER_BUCKET_NAMES = [
  'rev-stream-f0',
  'rev-stream-f1',
  'rev-stream-f2',
  'rev-stream-f3',
  'rev-stream-f4',
] as const;

export const FEATHER_STEP_MS = 55;
export const FEATHER_MAX_RANGES = 32;

interface FeatherRangeEntry {
  range: Range;
  stage: number; // 0..4
}

export interface HighlightRegistryLike {
  set: (name: string, highlight: unknown) => void;
  delete: (name: string) => void;
}

export interface FeatherRuntimeAdapter {
  isSupported: () => boolean;
  createHighlight: (ranges: Range[]) => unknown;
  registry: () => HighlightRegistryLike | null;
}

function getDefaultAdapter(): FeatherRuntimeAdapter {
  return {
    isSupported: () =>
      typeof CSS !== 'undefined' &&
      'highlights' in CSS &&
      typeof (globalThis as { Highlight?: unknown }).Highlight === 'function',
    createHighlight: (ranges: Range[]) => {
      const HighlightCtor = (globalThis as unknown as { Highlight: new (...r: Range[]) => unknown })
        .Highlight;
      return new HighlightCtor(...ranges);
    },
    registry: () => {
      if (typeof CSS === 'undefined' || !('highlights' in CSS)) return null;
      return (CSS as unknown as { highlights: HighlightRegistryLike }).highlights;
    },
  };
}

function findLastTextNode(root: Node): Text | null {
  const stack: Node[] = [root];
  let last: Text | null = null;
  while (stack.length > 0) {
    const cur = stack.pop()!;
    if (cur.nodeType === 3) {
      const txt = cur as Text;
      if ((txt.nodeValue ?? '').length > 0) {
        last = txt;
      }
    } else if (cur.childNodes && cur.childNodes.length > 0) {
      for (let i = 0; i < cur.childNodes.length; i += 1) {
        stack.push(cur.childNodes[i]!);
      }
    }
  }
  return last;
}

export class StreamFeatherController {
  private entries: FeatherRangeEntry[] = [];
  private timer: ReturnType<typeof setInterval> | null = null;
  private readonly adapter: FeatherRuntimeAdapter;
  private readonly stepMs: number;
  private readonly maxRanges: number;

  constructor(
    adapter: FeatherRuntimeAdapter = getDefaultAdapter(),
    stepMs: number = FEATHER_STEP_MS,
    maxRanges: number = FEATHER_MAX_RANGES,
  ) {
    this.adapter = adapter;
    this.stepMs = stepMs;
    this.maxRanges = maxRanges;
  }

  get activeRangeCount(): number {
    return this.entries.length;
  }

  get isTimerRunning(): boolean {
    return this.timer !== null;
  }

  /**
   * Register a newly streamed text tail inside containerEl without wrapping it in any DOM element.
   */
  pushTrailingDelta(containerEl: Node | null, addedCharCount: number): boolean {
    if (!containerEl || addedCharCount <= 0 || !this.adapter.isSupported()) {
      return false;
    }
    if (typeof document === 'undefined' || typeof document.createRange !== 'function') {
      return false;
    }

    const tailNode = findLastTextNode(containerEl);
    if (!tailNode) return false;

    const len = tailNode.data.length;
    if (len === 0) return false;

    const start = Math.max(0, len - addedCharCount);
    const range = document.createRange();
    try {
      range.setStart(tailNode, start);
      range.setEnd(tailNode, len);
    } catch {
      return false;
    }

    this.pushRange(range);
    return true;
  }

  /** Direct Range push (also convenient for deterministic unit tests). */
  pushRange(range: Range): void {
    if (!this.adapter.isSupported()) return;
    this.entries.push({ range, stage: 0 });
    if (this.entries.length > this.maxRanges) {
      this.entries.splice(0, this.entries.length - this.maxRanges);
    }
    this.syncHighlights();
    this.ensureTimer();
  }

  /** Advance all active ranges by one 55ms bucket; stops timer automatically when drained. */
  tick(): void {
    const next: FeatherRangeEntry[] = [];
    for (const entry of this.entries) {
      const nextStage = entry.stage + 1;
      if (nextStage < FEATHER_BUCKET_NAMES.length) {
        next.push({ range: entry.range, stage: nextStage });
      }
    }
    this.entries = next;
    this.syncHighlights();
    if (this.entries.length === 0) {
      this.stopTimer();
    }
  }

  clear(): void {
    this.entries = [];
    this.stopTimer();
    const reg = this.adapter.registry();
    if (!reg) return;
    for (const name of FEATHER_BUCKET_NAMES) {
      reg.delete(name);
    }
  }

  private ensureTimer(): void {
    if (this.timer !== null) return;
    this.timer = setInterval(() => this.tick(), this.stepMs);
  }

  private stopTimer(): void {
    if (this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  private syncHighlights(): void {
    const reg = this.adapter.registry();
    if (!reg) return;

    const buckets: Range[][] = FEATHER_BUCKET_NAMES.map(() => []);
    for (const entry of this.entries) {
      buckets[entry.stage]?.push(entry.range);
    }

    for (let i = 0; i < FEATHER_BUCKET_NAMES.length; i += 1) {
      const name = FEATHER_BUCKET_NAMES[i]!;
      const ranges = buckets[i]!;
      if (ranges.length > 0) {
        reg.set(name, this.adapter.createHighlight(ranges));
      } else {
        reg.delete(name);
      }
    }
  }
}

export const sharedStreamFeather = new StreamFeatherController();
