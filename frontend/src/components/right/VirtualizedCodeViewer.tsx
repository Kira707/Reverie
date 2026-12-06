import { useEffect, useMemo, useRef, useState } from 'react';
import { SYNTAX_TOKEN_COLOR, tokenizeCodeLine, type SyntaxToken } from '@/core/syntaxHighlight';

export const DEFAULT_LINE_HEIGHT = 22;
const DEFAULT_OVERSCAN = 18;
const GUTTER_AND_PADDING_PX = 84;

export interface VirtualWindowSlice {
  startIndex: number;
  endIndex: number;
  topOffset: number;
  totalHeight: number;
}

/**
 * Estimate visual row count of a single line when word-wrap is enabled.
 * Accounts for CJK wide characters (~2 columns) vs ASCII (~1 column).
 */
export function estimateWrappedLineCount(line: string, charsPerRow: number): number {
  if (!line || charsPerRow <= 4) return 1;
  let cols = 0;
  for (let i = 0; i < line.length; i += 1) {
    const code = line.charCodeAt(i);
    cols += code > 0x2e7f ? 2 : 1;
  }
  return Math.max(1, Math.ceil(cols / charsPerRow));
}

/**
 * Build cumulative top-offset array (length = lines.length + 1) for constant or wrapped rows.
 */
export function buildLineOffsets(
  lines: readonly string[],
  lineHeight: number,
  wordWrap: boolean,
  contentWidthPx: number,
): Float64Array {
  const count = lines.length;
  const offsets = new Float64Array(count + 1);
  if (!wordWrap) {
    for (let i = 0; i <= count; i += 1) {
      offsets[i] = i * lineHeight;
    }
    return offsets;
  }

  const charsPerRow = Math.max(20, Math.floor(Math.max(180, contentWidthPx) / 7.8));
  let y = 0;
  for (let i = 0; i < count; i += 1) {
    offsets[i] = y;
    y += estimateWrappedLineCount(lines[i] ?? '', charsPerRow) * lineHeight;
  }
  offsets[count] = y;
  return offsets;
}

/**
 * Binary-search the visible [startIndex, endIndex) window from cumulative offsets.
 */
export function computeVirtualWindow(
  offsets: Float64Array,
  scrollTop: number,
  viewportHeight: number,
  overscan = DEFAULT_OVERSCAN,
): VirtualWindowSlice {
  const totalLines = Math.max(0, offsets.length - 1);
  if (totalLines === 0) {
    return { startIndex: 0, endIndex: 0, topOffset: 0, totalHeight: 0 };
  }
  const totalHeight = offsets[totalLines] ?? 0;
  const clampedTop = Math.max(0, Math.min(scrollTop, totalHeight));
  const bottomEdge = clampedTop + Math.max(200, viewportHeight);

  // Lower bound for clampedTop
  let lo = 0;
  let hi = totalLines - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((offsets[mid + 1] ?? 0) <= clampedTop) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  const firstVisible = lo;

  // Upper bound for bottomEdge
  lo = firstVisible;
  hi = totalLines;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((offsets[mid] ?? 0) < bottomEdge) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  const lastVisible = lo;

  const startIndex = Math.max(0, firstVisible - overscan);
  const endIndex = Math.min(totalLines, lastVisible + overscan);
  return {
    startIndex,
    endIndex,
    topOffset: offsets[startIndex] ?? 0,
    totalHeight,
  };
}

interface VirtualizedCodeViewerProps {
  filePath: string;
  content: string;
  wordWrap: boolean;
  highlightSpan: { start: number; end: number } | null;
  firstLine?: number;
  totalLines?: number;
}

export function splitSourceLines(content: string): string[] {
  return content.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/);
}

/**
 * Viewport-virtualized code viewer (USR-12, USR-01):
 * - Renders only visible lines + overscan (~40-80 rows even for 10,000+ line files).
 * - Lazily tokenizes only visible lines with per-file memoization cache.
 * - Supports horizontal scroll (wordWrap=false) and accurate wrapped-line layout (wordWrap=true).
 * - Strict 0fps when idle.
 */
export function VirtualizedCodeViewer({
  filePath,
  content,
  wordWrap,
  highlightSpan,
  firstLine = 1,
  totalLines,
}: VirtualizedCodeViewerProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const tokenCacheRef = useRef<{ key: string; map: Map<number, SyntaxToken[]> }>({
    key: '',
    map: new Map(),
  });

  const [scrollTop, setScrollTop] = useState(0);
  const [viewportSize, setViewportSize] = useState({ width: 520, height: 520 });

  const lines = useMemo(
    () => (content || totalLines ? splitSourceLines(content) : []),
    [content, totalLines],
  );

  // Reset token cache whenever filePath or content identity changes
  const cacheKey = `${filePath}:${firstLine}:${content.length}:${content.slice(0, 64)}`;
  if (tokenCacheRef.current.key !== cacheKey) {
    tokenCacheRef.current = { key: cacheKey, map: new Map() };
  }

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const updateSize = () => {
      setViewportSize({
        width: el.clientWidth || 520,
        height: el.clientHeight || 520,
      });
    };
    updateSize();

    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(updateSize);
      ro.observe(el);
      return () => ro.disconnect();
    }
    window.addEventListener('resize', updateSize);
    return () => window.removeEventListener('resize', updateSize);
  }, []);

  // Reset scrollTop when switching to another file (unless jumping to a citation line)
  useEffect(() => {
    if (!highlightSpan && containerRef.current) {
      containerRef.current.scrollTop = 0;
      setScrollTop(0);
    }
  }, [filePath, highlightSpan]);

  const contentWidthPx = Math.max(180, viewportSize.width - GUTTER_AND_PADDING_PX);

  const offsets = useMemo(
    () => buildLineOffsets(lines, DEFAULT_LINE_HEIGHT, wordWrap, contentWidthPx),
    [lines, wordWrap, contentWidthPx],
  );

  // Scroll smoothly to citation target line
  useEffect(() => {
    if (!highlightSpan || !containerRef.current) return;
    const targetIdx = Math.max(0, Math.min(lines.length - 1, highlightSpan.start - firstLine));
    const targetTop = Math.max(0, (offsets[targetIdx] ?? 0) - viewportSize.height * 0.35);
    containerRef.current.scrollTop = targetTop;
    setScrollTop(targetTop);
  }, [highlightSpan, filePath, firstLine, lines.length, offsets, viewportSize.height]);

  const documentHeight = offsets[lines.length] ?? 0;
  // Keep short documents in the DOM for native selection, Find and jumps between citation boundaries.
  const needsWindow = documentHeight > viewportSize.height * 3 || content.length > 32_768;
  const windowSlice = needsWindow
    ? computeVirtualWindow(offsets, scrollTop, viewportSize.height, DEFAULT_OVERSCAN)
    : { startIndex: 0, endIndex: lines.length, topOffset: 0, totalHeight: documentHeight };

  const visibleIndices = useMemo(() => {
    const arr: number[] = [];
    for (let i = windowSlice.startIndex; i < windowSlice.endIndex; i += 1) {
      arr.push(i);
    }
    return arr;
  }, [windowSlice.startIndex, windowSlice.endIndex]);

  const getLineTokens = (idx: number, text: string): SyntaxToken[] => {
    const map = tokenCacheRef.current.map;
    const cached = map.get(idx);
    if (cached) return cached;
    const computed = tokenizeCodeLine(text, filePath);
    map.set(idx, computed);
    return computed;
  };

  const handleScroll = (e: React.UIEvent<HTMLDivElement>) => {
    if (needsWindow) setScrollTop(e.currentTarget.scrollTop);
  };

  if (lines.length === 0) {
    return (
      <div
        className="flex h-full items-center justify-center text-[12.5px]"
        style={{ color: 'var(--fg-muted)' }}
      >
        （空文件）
      </div>
    );
  }

  const gutterDigits = Math.max(2, String(totalLines ?? lines.length).length);

  return (
    <div
      ref={containerRef}
      data-testid="virtualized-code-viewer"
      data-word-wrap={wordWrap ? 'true' : 'false'}
      data-total-lines={totalLines ?? lines.length}
      onScroll={handleScroll}
      className={`rev-scroll h-full w-full overflow-y-auto ${
        wordWrap ? 'overflow-x-hidden' : 'overflow-x-auto'
      }`}
    >
      <div
        className={`font-mono-code relative py-3 ${wordWrap ? 'w-full' : 'min-w-max'}`}
        style={{ height: `${windowSlice.totalHeight + 24}px` }}
      >
        <div
          style={{
            transform: `translateY(${windowSlice.topOffset}px)`,
            willChange: 'transform',
          }}
        >
          {visibleIndices.map((idx) => {
            const lineNo = idx + firstLine;
            const lineText = lines[idx] ?? '';
            const isHl =
              highlightSpan !== null &&
              lineNo >= highlightSpan.start &&
              lineNo <= highlightSpan.end;
            const tokens = getLineTokens(idx, lineText);

            return (
              <div
                key={lineNo}
                data-code-line={lineNo}
                className="flex items-start px-4 text-[13px]"
                style={{
                  minHeight: `${DEFAULT_LINE_HEIGHT}px`,
                  lineHeight: `${DEFAULT_LINE_HEIGHT}px`,
                  backgroundColor: isHl ? 'var(--accent-cobalt-soft)' : 'transparent',
                }}
              >
                <span
                  className="tabular-nums mr-4 shrink-0 select-none text-right text-[12px]"
                  style={{
                    width: `${Math.max(28, gutterDigits * 8 + 6)}px`,
                    color: isHl ? 'var(--accent-cobalt-solid)' : 'var(--fg-placeholder)',
                  }}
                >
                  {lineNo}
                </span>
                <span
                  className={
                    wordWrap
                      ? 'min-w-0 flex-1 whitespace-pre-wrap break-words [overflow-wrap:anywhere]'
                      : 'whitespace-pre'
                  }
                >
                  {tokens.length === 0
                    ? '\u00A0'
                    : tokens.map((tok, tIdx) => (
                        <span key={tIdx} style={{ color: SYNTAX_TOKEN_COLOR[tok.kind] }}>
                          {tok.text}
                        </span>
                      ))}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
