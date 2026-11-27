import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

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

const SAFE_COMPONENTS: Components = {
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
  table: ({ children }) => (
    <div className="rev-scroll my-2.5 w-full overflow-x-auto">
      <table>{children}</table>
    </div>
  ),
};

interface SafeMarkdownProps {
  content: string;
  className?: string;
}

/**
 * Safe AST Markdown renderer: strictly skips raw HTML, filters dangerous URL schemes,
 * and never touches dangerouslySetInnerHTML.
 */
export function SafeMarkdown({ content, className = '' }: SafeMarkdownProps) {
  return (
    <div className={`rev-markdown ${className}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={SAFE_COMPONENTS}>
        {content}
      </ReactMarkdown>
    </div>
  );
}
