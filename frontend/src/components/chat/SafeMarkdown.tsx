import { Children, cloneElement, isValidElement, useMemo, useRef, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { parseRagRefTokens, parseWorkspacePdfRef } from '@/core/parsers';
import type { RagCitation } from '@/types/events';
import { CollapsibleCodeBlock } from './CollapsibleCodeBlock';
import { RagRefPill } from './RagRefPill';

function sanitizeHref(href: string | undefined): string | undefined {
  if (!href) return undefined;
  const trimmed = href.trim();
  if (
    trimmed.startsWith('http://') ||
    trimmed.startsWith('https://') ||
    trimmed.startsWith('mailto:') ||
    trimmed.startsWith('#')
  ) {
    return trimmed;
  }
  return undefined;
}

function hydrateRagRefs(
  nodes: ReactNode,
  citationsByChunkId: Record<string, RagCitation>,
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number, page?: number) => void,
): ReactNode {
  if (!onJumpToCitation) return nodes;

  return Children.map(nodes, (child, idx) => {
    if (typeof child === 'string') {
      if (!child.includes('[ref:')) return child;
      const segments = parseRagRefTokens(child);
      return segments.map((seg, sIdx) => {
        if (seg.kind === 'text') return seg.value;
        return (
          <RagRefPill
            key={`${idx}-${sIdx}-${seg.chunkId}`}
            chunkId={seg.chunkId}
            docName={seg.docName}
            pageLabel={seg.pageLabel}
            startLine={seg.startLine}
            endLine={seg.endLine}
            citation={citationsByChunkId[seg.chunkId]}
            onJumpToCitation={onJumpToCitation}
          />
        );
      });
    }

    if (isValidElement<{ children?: ReactNode }>(child) && child.props?.children !== undefined) {
      if (child.type === 'code' || child.type === 'pre') {
        return child;
      }
      return cloneElement(child, {
        children: hydrateRagRefs(child.props.children, citationsByChunkId, onJumpToCitation),
      });
    }

    return child;
  });
}

function extractCodePayload(children: ReactNode): { code: string; language: string } | null {
  const arr = Children.toArray(children);
  const first = arr[0];
  if (isValidElement<{ className?: string; children?: ReactNode }>(first)) {
    const cls = first.props.className ?? '';
    const langMatch = /language-([\w+-]+)/.exec(cls);
    const language = langMatch?.[1] ?? 'text';
    const rawText = Children.toArray(first.props.children)
      .map((c) => (typeof c === 'string' || typeof c === 'number' ? String(c) : ''))
      .join('');
    return { code: rawText, language };
  }
  return null;
}

interface SafeMarkdownProps {
  content: string;
  className?: string;
  isStreaming?: boolean;
  citationsByChunkId?: Record<string, RagCitation>;
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number, page?: number) => void;
}

/**
 * Safe AST Markdown renderer: strictly skips raw HTML, filters dangerous URL schemes,
 * renders inline [ref:...] citations as interactive RagRefPills, wraps fenced code blocks
 * in CollapsibleCodeBlock (sticky header + scrollTop-compensated collapse when >= 48 lines),
 * and never touches dangerouslySetInnerHTML.
 */
export function SafeMarkdown({
  content,
  className = '',
  isStreaming = false,
  citationsByChunkId = {},
  onJumpToCitation,
}: SafeMarkdownProps) {
  const latestRef = useRef({ citationsByChunkId, onJumpToCitation, isStreaming });
  latestRef.current = { citationsByChunkId, onJumpToCitation, isStreaming };

  const components = useMemo<Components>(
    () => ({
      a: ({ href, children }) => {
        const jump = latestRef.current.onJumpToCitation;
        const pdfRef = parseWorkspacePdfRef(href);
        if (jump && pdfRef) {
          return (
            <button type="button" className="text-[var(--fg-cobalt)] underline underline-offset-2"
              onClick={() => jump(pdfRef.path, undefined, undefined, pdfRef.page)}>
              {children}
            </button>
          );
        }
        const safe = sanitizeHref(href);
        if (!safe) {
          return <span>{children}</span>;
        }
        return (
          <a href={safe} target="_blank" rel="noopener noreferrer">
            {children}
          </a>
        );
      },
      p: ({ children }) => {
        const { citationsByChunkId: cites, onJumpToCitation: jump } = latestRef.current;
        return <p>{hydrateRagRefs(children, cites, jump)}</p>;
      },
      li: ({ children }) => {
        const { citationsByChunkId: cites, onJumpToCitation: jump } = latestRef.current;
        return <li>{hydrateRagRefs(children, cites, jump)}</li>;
      },
      blockquote: ({ children }) => {
        const { citationsByChunkId: cites, onJumpToCitation: jump } = latestRef.current;
        return <blockquote>{hydrateRagRefs(children, cites, jump)}</blockquote>;
      },
      td: ({ children }) => {
        const { citationsByChunkId: cites, onJumpToCitation: jump } = latestRef.current;
        return <td>{hydrateRagRefs(children, cites, jump)}</td>;
      },
      table: ({ children }) => (
        <div
          className="rev-scroll rev-markdown-table my-2.5 w-full max-w-full overflow-x-auto"
          role="region"
          aria-label="表格（可横向滚动）"
          tabIndex={0}
        >
          <table>{children}</table>
        </div>
      ),
      pre: ({ children }) => {
        const payload = extractCodePayload(children);
        if (!payload) {
          return <pre>{children}</pre>;
        }
        return (
          <CollapsibleCodeBlock
            code={payload.code}
            language={payload.language}
            isStreaming={latestRef.current.isStreaming}
          />
        );
      },
    }),
    [],
  );

  return (
    <div className={`rev-markdown ${className}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={components}>
        {content}
      </ReactMarkdown>
    </div>
  );
}
