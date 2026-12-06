import type { ToolSource } from '@/types/events';

const SOURCE_LABELS: Record<Exclude<ToolSource['source_kind'], 'runtime'>, string> = {
  web_search: '外部搜索',
  web_fetch: '外部网页',
  mcp: '外部 MCP',
  document: '外部文档',
  workspace: '工作区资料',
  command_output: '命令输出',
  subagent: '子代理报告',
};

export function SourceBadge({ source }: { source: ToolSource }) {
  if (source.source_kind === 'runtime') return null;
  const origin = source.final_url ?? source.original_path ?? source.path ??
    (source.server && source.tool ? `${source.server}/${source.tool}` : source.provider);
  return (
    <span
      data-source-kind={source.source_kind}
      title={origin ? `${origin} · 仅作证据` : '仅作证据'}
      className="shrink-0 rounded bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--fg-muted)]"
    >
      {SOURCE_LABELS[source.source_kind]}
    </span>
  );
}
