import { describe, expect, it } from 'vitest';
import {
  DEFAULT_LINE_HEIGHT,
  buildLineOffsets,
  computeVirtualWindow,
  estimateWrappedLineCount,
} from './VirtualizedCodeViewer';

describe('VirtualizedCodeViewer window & word-wrap math (Wave F3)', () => {
  it('slices a bounded visible window for 10,000-line files at top, mid, and bottom (USR-12)', () => {
    const lines = Array.from({ length: 10_000 }, (_, i) => `const line_${i} = ${i};`);
    const offsets = buildLineOffsets(lines, DEFAULT_LINE_HEIGHT, false, 600);
    expect(offsets[10_000]).toBe(10_000 * DEFAULT_LINE_HEIGHT);

    const topSlice = computeVirtualWindow(offsets, 0, 500, 12);
    expect(topSlice.startIndex).toBe(0);
    expect(topSlice.endIndex - topSlice.startIndex).toBeLessThan(60);

    const midSlice = computeVirtualWindow(offsets, 5_000 * DEFAULT_LINE_HEIGHT, 500, 12);
    expect(midSlice.startIndex).toBeGreaterThan(4_980);
    expect(midSlice.endIndex).toBeLessThan(5_050);
    expect(midSlice.endIndex - midSlice.startIndex).toBeLessThan(60);

    const endSlice = computeVirtualWindow(offsets, 9_990 * DEFAULT_LINE_HEIGHT, 500, 12);
    expect(endSlice.endIndex).toBe(10_000);
    expect(endSlice.startIndex).toBeGreaterThan(9_950);
  });

  it('estimates wrapped heights accurately for long ASCII and CJK lines when wordWrap=true (USR-01)', () => {
    const shortLine = 'hello';
    const longAscii = 'a'.repeat(240);
    const longCjk = '中'.repeat(60);

    expect(estimateWrappedLineCount(shortLine, 60)).toBe(1);
    expect(estimateWrappedLineCount(longAscii, 60)).toBe(4);
    expect(estimateWrappedLineCount(longCjk, 60)).toBe(2);

    const offsets = buildLineOffsets([shortLine, longAscii, longCjk], DEFAULT_LINE_HEIGHT, true, 468);
    expect(offsets[1]!).toBe(DEFAULT_LINE_HEIGHT);
    expect(offsets[2]!).toBeGreaterThan(offsets[1]! + DEFAULT_LINE_HEIGHT);
    expect(offsets[3]!).toBeGreaterThan(offsets[2]! + DEFAULT_LINE_HEIGHT);
  });
});
