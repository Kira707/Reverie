import { useState } from 'react';
import { FileText } from 'lucide-react';
import type { RagCitation } from '@/types/events';

interface RagRefPillProps {
  chunkId: string;
  docName: string;
  pageLabel: string;
  startLine?: number;
  endLine?: number;
  citation?: RagCitation;
  onJumpToCitation: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}

/**
 * 20px graphite pill with cobalt fine border (§4.3 #7).
 * Hover previews first 160 chars of snippet; click jumps directly to Tab 3 .parsed/ highlighted lines.
 */
export function RagRefPill({
  chunkId,
  docName,
  pageLabel,
  startLine,
  endLine,
  citation,
  onJumpToCitation,
}: RagRefPillProps) {
  const [hovered, setHovered] = useState(false);

  const displayName = citation?.doc_name || docName;
  const displayPage =
    citation?.page_no !== null && citation?.page_no !== undefined
      ? `P.${citation.page_no}`
      : pageLabel.replace(/^p\./i, 'P.');

  const targetPath = citation?.parsed_path || `.parsed/${displayName}`;
  const pdfPage = /\.pdf$/i.test(targetPath)
    ? citation?.page_no ?? Number(/^p\.(\d+)$/i.exec(pageLabel)?.[1])
    : undefined;
  const targetStart = /\.pdf$/i.test(targetPath) ? undefined : citation?.start_line ?? startLine;
  const targetEnd = targetStart === undefined ? undefined : citation?.end_line ?? endLine;

  const snippetPreview = citation?.snippet
    ? citation.snippet.length > 160
      ? `${citation.snippet.slice(0, 160)}…`
      : citation.snippet
    : null;

  return (
    <span
      className="relative mx-0.5 inline-flex align-middle"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      <button
        type="button"
        data-testid="rag-ref-pill"
        data-chunk-id={chunkId}
        onClick={() => onJumpToCitation(targetPath, targetStart, targetEnd, pdfPage && pdfPage > 0 ? pdfPage : undefined)}
        className="inline-flex h-[20px] items-center gap-1 rounded-full px-2 font-mono text-[11px] leading-none transition-colors hover:bg-[var(--accent-cobalt-soft)]"
        style={{
          backgroundColor: 'var(--bg-tonal-3)',
          border: '1px solid var(--accent-cobalt-border)',
          color: 'var(--accent-cobalt-solid)',
        }}
      >
        <FileText size={10} className="shrink-0" />
        <span className="max-w-[140px] truncate">{displayName}</span>
        <span>·</span>
        <span className="tabular-nums">{displayPage}</span>
      </button>

      {hovered && (
        <span
          role="tooltip"
          className="optical-popover pointer-events-none absolute bottom-[26px] left-1/2 z-40 w-[280px] -translate-x-1/2 rounded-[10px] p-2.5 text-left text-[11.5px] leading-[1.5]"
        >
          <span className="mb-1 flex items-center justify-between gap-2 font-mono text-[10.5px]">
            <span className="truncate font-semibold" style={{ color: 'var(--accent-cobalt-solid)' }}>
              {targetPath}
            </span>
            {targetStart !== undefined && (
              <span className="tabular-nums shrink-0" style={{ color: 'var(--fg-muted)' }}>
                L{targetStart}
                {targetEnd && targetEnd !== targetStart ? `-L${targetEnd}` : ''}
              </span>
            )}
          </span>
          <span className="block" style={{ color: 'var(--fg-secondary)' }}>
            {snippetPreview ?? `点击定位至右侧文件检查器 (${chunkId})`}
          </span>
          {citation && (
            <span
              className="tabular-nums mt-1.5 flex items-center gap-2 font-mono text-[10px]"
              style={{ color: 'var(--fg-muted)' }}
            >
              <span>Rerank {citation.rerank_score.toFixed(3)}</span>
              <span>·</span>
              <span>RRF {citation.rrf_score.toFixed(4)}</span>
            </span>
          )}
        </span>
      )}
    </span>
  );
}
