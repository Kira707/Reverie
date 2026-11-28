import { useMemo } from 'react';
import { parseUnifiedDiff } from '@/core/parsers';

interface InlineDiffViewProps {
  uiDiff: string;
}

/**
 * In-place Unified Diff view for write/edit tools (§4.3 #3).
 * Surface --bg-tonal-0, 44px sticky line-number gutter, emerald/coral gradient bands + 2px left edge.
 */
export function InlineDiffView({ uiDiff }: InlineDiffViewProps) {
  const parsed = useMemo(() => parseUnifiedDiff(uiDiff), [uiDiff]);

  return (
    <div
      data-testid="inline-diff-view"
      className="overflow-hidden rounded-[8px]"
      style={{
        backgroundColor: 'var(--bg-tonal-0)',
        border: '1px solid var(--border-subtle)',
      }}
    >
      <div
        className="flex items-center justify-between px-3 py-1 text-[11px]"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <span className="font-mono font-medium" style={{ color: 'var(--fg-muted)' }}>
          Unified Diff
        </span>
        <div className="tabular-nums flex items-center gap-2 font-mono">
          <span style={{ color: 'var(--accent-emerald-solid)' }}>+{parsed.added}</span>
          <span style={{ color: 'var(--accent-coral-solid)' }}>-{parsed.removed}</span>
        </div>
      </div>

      <div className="rev-scroll max-h-[340px] overflow-auto">
        <div className="font-mono-code min-w-full w-max">
          {parsed.lines.map((line, idx) => {
            if (line.kind === 'header') {
              return (
                <div
                  key={idx}
                  className="px-3 py-0.5 text-[11.5px]"
                  style={{ color: 'var(--fg-muted)' }}
                >
                  {line.text}
                </div>
              );
            }

            if (line.kind === 'hunk') {
              return (
                <div
                  key={idx}
                  className="px-3 py-0.5 text-[11.5px]"
                  style={{
                    backgroundColor: 'var(--accent-cobalt-soft)',
                    color: 'var(--accent-cobalt-solid)',
                  }}
                >
                  {line.text}
                </div>
              );
            }

            const isAdd = line.kind === 'add';
            const isDel = line.kind === 'del';
            const displayLineNo = isDel ? line.oldLine : line.newLine ?? line.oldLine;
            const prefix = isAdd ? '+' : isDel ? '-' : ' ';

            return (
              <div
                key={idx}
                className="flex items-stretch"
                style={{
                  backgroundImage: isAdd
                    ? 'linear-gradient(90deg, rgba(76,195,138,0.16), rgba(76,195,138,0.04))'
                    : isDel
                      ? 'linear-gradient(90deg, rgba(238,96,85,0.15), rgba(238,96,85,0.04))'
                      : undefined,
                  borderLeft: isAdd
                    ? '2px solid var(--accent-emerald-solid)'
                    : isDel
                      ? '2px solid var(--accent-coral-solid)'
                      : '2px solid transparent',
                }}
              >
                <span
                  className="tabular-nums sticky left-0 shrink-0 select-none px-2 text-right text-[11px]"
                  style={{
                    width: '44px',
                    backgroundColor: 'var(--bg-tonal-0)',
                    color: 'var(--fg-placeholder)',
                    borderRight: '1px solid var(--border-subtle)',
                  }}
                >
                  {displayLineNo ?? ''}
                </span>
                <span
                  className="w-4 shrink-0 select-none text-center"
                  style={{
                    color: isAdd
                      ? 'var(--accent-emerald-solid)'
                      : isDel
                        ? 'var(--accent-coral-solid)'
                        : 'var(--fg-placeholder)',
                  }}
                >
                  {prefix}
                </span>
                <span
                  className="whitespace-pre pr-4"
                  style={{
                    color: isAdd || isDel ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                  }}
                >
                  {line.text}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
