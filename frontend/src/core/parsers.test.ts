import { describe, expect, it } from 'vitest';
import { parseRagRefTokens, parseUnifiedDiff, parseWorkspacePdfRef } from './parsers';

describe('parsers (Unified Diff & RAG [ref:...] tokens)', () => {
  it('parses unified diff hunks, line numbers, and add/del counters', () => {
    const sample = [
      '--- a/notes.md',
      '+++ b/notes.md',
      '@@ -1,3 +1,4 @@',
      ' line one',
      '-old line',
      '+new line A',
      '+new line B',
      ' line three',
    ].join('\n');

    const parsed = parseUnifiedDiff(sample);
    expect(parsed.added).toBe(2);
    expect(parsed.removed).toBe(1);
    const delLine = parsed.lines.find((l) => l.kind === 'del');
    expect(delLine?.oldLine).toBe(2);
    expect(delLine?.newLine).toBeNull();
    const addLines = parsed.lines.filter((l) => l.kind === 'add');
    expect(addLines.map((l) => l.newLine)).toEqual([2, 3]);
  });

  it('extracts both 3-part and 4-part inline RAG reference tokens cleanly', () => {
    const text =
      'RRF improves recall [ref:chk_01 | paper.md | p.4] and maintains precision [ref:chk_02 | paper.md | p.7 | L42-L55].';
    const segments = parseRagRefTokens(text);

    expect(segments).toHaveLength(5);
    expect(segments[1]).toEqual({
      kind: 'ref',
      raw: '[ref:chk_01 | paper.md | p.4]',
      chunkId: 'chk_01',
      docName: 'paper.md',
      pageLabel: 'p.4',
      startLine: undefined,
      endLine: undefined,
    });
    expect(segments[3]).toEqual({
      kind: 'ref',
      raw: '[ref:chk_02 | paper.md | p.7 | L42-L55]',
      chunkId: 'chk_02',
      docName: 'paper.md',
      pageLabel: 'p.7',
      startLine: 42,
      endLine: 55,
    });
  });

  it('opens encoded workspace PDF references with a valid one-based page', () => {
    expect(parseWorkspacePdfRef('./papers/Annual%20Report.PDF#page=12')).toEqual({
      path: 'papers/Annual Report.PDF', page: 12,
    });
    expect(parseWorkspacePdfRef('https://example.com/report.pdf#page=12')).toBeNull();
    expect(parseWorkspacePdfRef('%2E%2E/report.pdf#page=12')).toBeNull();
    expect(parseWorkspacePdfRef('report%ZZ.pdf#page=12')).toBeNull();
    expect(parseWorkspacePdfRef('report.pdf#page=0')).toBeNull();
  });
});
