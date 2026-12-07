/**
 * Pure, zero-React parsers for Unified Diff rendering and inline RAG [ref:...] tokens.
 */

export interface DiffLine {
  kind: 'header' | 'hunk' | 'add' | 'del' | 'context';
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

export interface ParsedUnifiedDiff {
  lines: DiffLine[];
  added: number;
  removed: number;
}

const HUNK_REGEX = /^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@/;

export function parseUnifiedDiff(raw: string): ParsedUnifiedDiff {
  const rawLines = raw.replace(/\r\n/g, '\n').split('\n');
  const lines: DiffLine[] = [];
  let oldNum = 0;
  let newNum = 0;
  let oldRemaining = 0;
  let newRemaining = 0;
  let added = 0;
  let removed = 0;

  for (let i = 0; i < rawLines.length; i += 1) {
    const line = rawLines[i] ?? '';
    if (i === rawLines.length - 1 && line === '') continue;

    if (oldRemaining <= 0 && newRemaining <= 0 &&
        (line.startsWith('--- ') || line.startsWith('+++ '))) {
      lines.push({ kind: 'header', oldLine: null, newLine: null, text: line });
      continue;
    }

    const hunk = HUNK_REGEX.exec(line);
    if (hunk) {
      oldNum = Number.parseInt(hunk[1] ?? '1', 10);
      newNum = Number.parseInt(hunk[3] ?? '1', 10);
      oldRemaining = Number(hunk[2] ?? 1);
      newRemaining = Number(hunk[4] ?? 1);
      lines.push({ kind: 'hunk', oldLine: null, newLine: null, text: line });
      continue;
    }

    if (line.startsWith('+')) {
      added += 1;
      lines.push({ kind: 'add', oldLine: null, newLine: newNum, text: line.slice(1) });
      newNum += 1;
      newRemaining -= 1;
      continue;
    }

    if (line.startsWith('-')) {
      removed += 1;
      lines.push({ kind: 'del', oldLine: oldNum, newLine: null, text: line.slice(1) });
      oldNum += 1;
      oldRemaining -= 1;
      continue;
    }

    if (line.startsWith(' ')) {
      lines.push({ kind: 'context', oldLine: oldNum, newLine: newNum, text: line.slice(1) });
      oldNum += 1;
      newNum += 1;
      oldRemaining -= 1;
      newRemaining -= 1;
      continue;
    }

    lines.push({ kind: 'context', oldLine: null, newLine: null, text: line });
  }

  return { lines, added, removed };
}

export function parseWorkspacePdfRef(href?: string): { path: string; page: number } | null {
  const match = /^([^#?]+\.pdf)#page=([1-9]\d*)$/i.exec(href ?? '');
  if (!match?.[1] || !match[2]) return null;
  const page = Number(match[2]);
  if (!Number.isSafeInteger(page)) return null;
  try {
    const path = decodeURIComponent(match[1]).replace(/^\.\//, '');
    if (path.startsWith('/') || /[:\\\x00-\x1f]/.test(path) || path.split('/').includes('..')) return null;
    return { path, page };
  } catch {
    return null;
  }
}

export interface ParsedRagRef {
  kind: 'ref';
  raw: string;
  chunkId: string;
  docName: string;
  pageLabel: string;
  startLine?: number;
  endLine?: number;
}

export type RagTextSegment =
  | { kind: 'text'; value: string }
  | ParsedRagRef;

const RAG_REF_REGEX = /\[ref:([^|\]]+)\|([^|\]]+)\|([^|\]]+)(?:\|([^\]]+))?\]/g;
const LINE_SPAN_REGEX = /L(\d+)(?:\s*-\s*L?(\d+))?/i;

export function parseRagRefTokens(text: string): RagTextSegment[] {
  if (!text.includes('[ref:')) {
    return [{ kind: 'text', value: text }];
  }

  const segments: RagTextSegment[] = [];
  let lastIndex = 0;
  RAG_REF_REGEX.lastIndex = 0;

  let match: RegExpExecArray | null;
  while ((match = RAG_REF_REGEX.exec(text)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ kind: 'text', value: text.slice(lastIndex, match.index) });
    }

    const chunkId = (match[1] ?? '').trim();
    const docName = (match[2] ?? '').trim();
    const pageLabel = (match[3] ?? '').trim();
    const extraSpan = (match[4] ?? '').trim();

    let startLine: number | undefined;
    let endLine: number | undefined;
    if (extraSpan) {
      const spanMatch = LINE_SPAN_REGEX.exec(extraSpan);
      if (spanMatch) {
        startLine = Number.parseInt(spanMatch[1] ?? '', 10);
        endLine = spanMatch[2] ? Number.parseInt(spanMatch[2], 10) : startLine;
      }
    }

    segments.push({
      kind: 'ref',
      raw: match[0],
      chunkId,
      docName,
      pageLabel,
      startLine,
      endLine,
    });

    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    segments.push({ kind: 'text', value: text.slice(lastIndex) });
  }

  return segments;
}
