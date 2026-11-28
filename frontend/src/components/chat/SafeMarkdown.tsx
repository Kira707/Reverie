import { Children, cloneElement, isValidElement, useMemo, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { parseRagRefTokens } from '@/core/parsers';
import type { RagCitation } from '@/types/events';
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
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number) => void,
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

interface SafeMarkdownProps {
  content: string;
  className?: string;
  citationsByChunkId?: Record<string, RagCitation>;
  onJumpToCitation?: (path: string, startLine?: number, endLine?: number) => void;
}

/**
 * Safe AST Markdown renderer: strictly skips raw HTML, filters dangerous URL schemes,
 * renders inline [ref:...] citations as interactive RagRefPills, and never touches dangerouslySetInnerHTML.
 */
export function SafeMarkdown({
  content,
  className = '',
  citationsByChunkId = {},
  onJumpToCitation,
}: SafeMarkdownProps) {
  const components = useMemo<Components>(
    () => ({
      a: ({ href, children }) => {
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
      p: ({ children }) => (
        <p>{hydrateRagRefs(children, citationsByChunkId, onJumpToCitation)}</p>
      ),
      li: ({ children }) => (
        <li>{hydrateRagRefs(children, citationsByChunkId, onJumpToCitation)}</li>
      ),
      blockquote: ({ children }) => (
        <blockquote>{hydrateRagRefs(children, citationsByChunkId, onJumpToCitation)}</blockquote>
      ),
      td: ({ children }) => (
        <td>{hydrateRagRefs(children, citationsByChunkId, onJumpToCitation)}</td>
      ),
      table: ({ children }) => (
        <div className="rev-scroll my-2.5 w-full overflow-x-auto">
          <table>{children}</table>
        </div>
      ),
    }),
    [citationsByChunkId, onJumpToCitation],
  );

  return (
    <div className={`rev-markdown ${className}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={components}>
        {content}
      </ReactMarkdown>
    </div>
  );
}
