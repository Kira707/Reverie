import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Archive,
  ChevronDown,
  ChevronRight,
  Download,
  FileCode2,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  Globe,
  Image as ImageIcon,
  Loader2,
  RefreshCw,
  Search,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  getProjectArchiveUrl,
  getProjectFileDownloadUrl,
  previewProjectFileApi,
} from '@/api/client';
import type { FileEntry, FilePreviewResponse } from '@/types/api';
import type { PreviewAnchor } from '@/types/ui';

type FileKind = 'image' | 'table' | 'html' | 'text';

function classifyFileKind(path: string): FileKind {
  const lower = path.toLowerCase();
  if (
    lower.endsWith('.png') ||
    lower.endsWith('.svg') ||
    lower.endsWith('.jpg') ||
    lower.endsWith('.jpeg') ||
    lower.endsWith('.webp')
  ) {
    return 'image';
  }
  if (lower.endsWith('.csv') || lower.endsWith('.tsv') || lower.endsWith('.jsonl')) {
    return 'table';
  }
  if (lower.endsWith('.html') || lower.endsWith('.htm')) {
    return 'html';
  }
  return 'text';
}

function parseDelimitedLine(line: string, delimiter: string): string[] {
  const cells: string[] = [];
  let cur = '';
  let inQuotes = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]!;
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        cur += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === delimiter && !inQuotes) {
      cells.push(cur);
      cur = '';
    } else {
      cur += ch;
    }
  }
  cells.push(cur);
  return cells;
}

function parseTabularPreview(
  path: string,
  content: string,
): { headers: string[]; rows: string[][] } {
  const lines = content
    .replace(/\r\n/g, '\n')
    .split('\n')
    .filter((l) => l.trim().length > 0);
  if (lines.length === 0) return { headers: [], rows: [] };

  if (path.toLowerCase().endsWith('.jsonl')) {
    const objects: Array<Record<string, unknown>> = [];
    const headerSet = new Set<string>();
    for (const line of lines.slice(0, 400)) {
      try {
        const obj = JSON.parse(line) as Record<string, unknown>;
        if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
          objects.push(obj);
          for (const key of Object.keys(obj)) headerSet.add(key);
        }
      } catch {
        // Ignore malformed JSONL line
      }
    }
    const headers = Array.from(headerSet);
    const rows = objects.map((obj) =>
      headers.map((h) => {
        const val = obj[h];
        if (val === null || val === undefined) return '';
        return typeof val === 'string' ? val : JSON.stringify(val);
      }),
    );
    return { headers, rows };
  }

  const delimiter = path.toLowerCase().endsWith('.tsv') ? '\t' : ',';
  const headers = parseDelimitedLine(lines[0] ?? '', delimiter);
  const rows = lines.slice(1, 501).map((line) => parseDelimitedLine(line, delimiter));
  return { headers, rows };
}

function ImagePanZoomCanvas({ src, alt }: { src: string; alt: string }) {
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const dragStartRef = useRef({ x: 0, y: 0, ox: 0, oy: 0 });

  useEffect(() => {
    setZoom(1);
    setOffset({ x: 0, y: 0 });
  }, [src]);

  const handleWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    setZoom((z) => Math.max(0.25, Math.min(4, Number((z * factor).toFixed(2)))));
  };

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div
        className="flex items-center justify-between gap-2 px-3 py-1.5 text-[11px]"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <span style={{ color: 'var(--fg-muted)' }}>滚轮缩放 (25%~400%) · 拖拽平移</span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.25, Number((z - 0.25).toFixed(2))))}
            className="rounded p-1 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="缩小"
          >
            <ZoomOut size={12} />
          </button>
          <button
            type="button"
            onClick={() => {
              setZoom(1);
              setOffset({ x: 0, y: 0 });
            }}
            className="tabular-nums rounded px-1.5 py-0.5 font-mono hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-primary)' }}
          >
            {Math.round(zoom * 100)}%
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(4, Number((z + 0.25).toFixed(2))))}
            className="rounded p-1 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="放大"
          >
            <ZoomIn size={12} />
          </button>
        </div>
      </div>

      <div
        onWheel={handleWheel}
        onPointerDown={(e) => {
          e.currentTarget.setPointerCapture(e.pointerId);
          setDragging(true);
          dragStartRef.current = { x: e.clientX, y: e.clientY, ox: offset.x, oy: offset.y };
        }}
        onPointerMove={(e) => {
          if (!dragging) return;
          setOffset({
            x: dragStartRef.current.ox + (e.clientX - dragStartRef.current.x),
            y: dragStartRef.current.oy + (e.clientY - dragStartRef.current.y),
          });
        }}
        onPointerUp={(e) => {
          if (e.currentTarget.hasPointerCapture(e.pointerId)) {
            e.currentTarget.releasePointerCapture(e.pointerId);
          }
          setDragging(false);
        }}
        className="relative flex flex-1 cursor-grab items-center justify-center overflow-hidden active:cursor-grabbing"
        style={{
          backgroundColor: 'var(--bg-tonal-0)',
          backgroundImage:
            'linear-gradient(45deg, var(--border-subtle) 25%, transparent 25%), linear-gradient(-45deg, var(--border-subtle) 25%, transparent 25%), linear-gradient(45deg, transparent 75%, var(--border-subtle) 75%), linear-gradient(-45deg, transparent 75%, var(--border-subtle) 75%)',
          backgroundSize: '16px 16px',
          backgroundPosition: '0 0, 0 8px, 8px -8px, -8px 0px',
        }}
      >
        <img
          src={src}
          alt={alt}
          draggable={false}
          className="max-h-full max-w-full select-none object-contain"
          style={{
            transform: `translate(${offset.x}px, ${offset.y}px) scale(${zoom})`,
            transformOrigin: 'center center',
          }}
        />
      </div>
    </div>
  );
}

function TabularViewer({ path, content }: { path: string; content: string }) {
  const [filter, setFilter] = useState('');
  const parsed = useMemo(() => parseTabularPreview(path, content), [path, content]);

  const filteredRows = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return parsed.rows;
    return parsed.rows.filter((row) => row.some((cell) => cell.toLowerCase().includes(q)));
  }, [parsed.rows, filter]);

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div
        className="flex items-center justify-between gap-2 px-3 py-1.5"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div
          className="flex h-6 flex-1 items-center gap-1.5 rounded-[5px] px-2"
          style={{
            backgroundColor: 'var(--bg-tonal-0)',
            border: '1px solid var(--border-subtle)',
          }}
        >
          <Search size={11} style={{ color: 'var(--fg-placeholder)' }} />
          <input
            type="text"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="过滤表格内容…"
            className="w-full bg-transparent text-[11.5px] outline-none placeholder:text-[var(--fg-placeholder)]"
          />
        </div>
        <span className="tabular-nums shrink-0 font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
          {filteredRows.length} / {parsed.rows.length} rows
        </span>
      </div>

      <div className="rev-scroll flex-1 overflow-auto" style={{ backgroundColor: 'var(--bg-tonal-0)' }}>
        <table className="w-full border-collapse text-left font-mono text-[11.5px]">
          <thead>
            <tr>
              {parsed.headers.map((h, i) => (
                <th
                  key={`${i}-${h}`}
                  className="sticky top-0 z-10 whitespace-nowrap px-2.5 py-1.5 font-semibold"
                  style={{
                    backgroundColor: 'var(--bg-tonal-3)',
                    borderBottom: '1px solid var(--border-strong)',
                    borderRight: '1px solid var(--border-subtle)',
                    color: 'var(--fg-primary)',
                  }}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredRows.map((row, rIdx) => (
              <tr key={rIdx} className="hover:bg-[var(--hover-wash)]">
                {parsed.headers.map((_, cIdx) => (
                  <td
                    key={cIdx}
                    className="max-w-[240px] truncate whitespace-nowrap px-2.5 py-1"
                    style={{
                      borderBottom: '1px solid var(--border-subtle)',
                      borderRight: '1px solid var(--border-subtle)',
                      color: 'var(--fg-secondary)',
                    }}
                    title={row[cIdx] ?? ''}
                  >
                    {row[cIdx] ?? ''}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

interface WorkspacePreviewTabProps {
  projectId: string | null;
  projectFiles: FileEntry[];
  previewAnchor: PreviewAnchor | null;
  onRefreshFiles: () => void;
}

/**
 * Inspector Tab 3: Workspace & Artifacts Mini Omni Viewer (§4.4 Tab 3).
 * Groups files into Workspace Files / .parsed/ / .artifacts/ and supports line-highlighted
 * code/Markdown, pan/zoom images, sticky CSV/TSV/JSONL tables, and isolated HTML iframe.
 */
export function WorkspacePreviewTab({
  projectId,
  projectFiles,
  previewAnchor,
  onRefreshFiles,
}: WorkspacePreviewTabProps) {
  const [selectedPath, setSelectedPath] = useState<string | null>(
    () => previewAnchor?.path ?? null,
  );
  const [highlightSpan, setHighlightSpan] = useState<{ start: number; end: number } | null>(() =>
    previewAnchor?.startLine !== undefined
      ? {
          start: previewAnchor.startLine,
          end: previewAnchor.endLine ?? previewAnchor.startLine,
        }
      : null,
  );
  const [preview, setPreview] = useState<FilePreviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const highlightRowRef = useRef<HTMLDivElement>(null);

  const regularFiles = useMemo(
    () => projectFiles.filter((f) => !f.is_dir),
    [projectFiles],
  );

  const groups = useMemo(() => {
    const workspace: FileEntry[] = [];
    const parsed: FileEntry[] = [];
    const artifacts: FileEntry[] = [];
    for (const f of regularFiles) {
      if (f.path.startsWith('.parsed/')) parsed.push(f);
      else if (f.path.startsWith('.artifacts/')) artifacts.push(f);
      else workspace.push(f);
    }
    return [
      { id: 'workspace', label: 'Workspace Files', entries: workspace, showZip: true },
      { id: 'parsed', label: '.parsed/', entries: parsed, showZip: false },
      { id: 'artifacts', label: '.artifacts/', entries: artifacts, showZip: false },
    ];
  }, [regularFiles]);

  // Follow external jump anchors (e.g. RagRefPill click or KbModal citation jump) immediately.
  useEffect(() => {
    if (!previewAnchor) return;
    setSelectedPath(previewAnchor.path);
    if (previewAnchor.startLine !== undefined) {
      setHighlightSpan({
        start: previewAnchor.startLine,
        end: previewAnchor.endLine ?? previewAnchor.startLine,
      });
    } else {
      setHighlightSpan(null);
    }
  }, [previewAnchor]);

  // Auto-select first file only when neither selectedPath nor an active previewAnchor is set
  useEffect(() => {
    if (!selectedPath && !previewAnchor && regularFiles.length > 0) {
      setSelectedPath(regularFiles[0]!.path);
    }
  }, [selectedPath, previewAnchor, regularFiles]);

  // Fetch file content whenever selectedPath changes (for non-image files)
  useEffect(() => {
    if (!projectId || !selectedPath) {
      setPreview(null);
      return;
    }
    const kind = classifyFileKind(selectedPath);
    if (kind === 'image') {
      setPreview(null);
      setError(null);
      setLoading(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    void previewProjectFileApi(projectId, selectedPath)
      .then((res) => {
        if (!cancelled) {
          setPreview(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setPreview(null);
          setError(err instanceof Error ? err.message : '预览文件失败');
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, selectedPath]);

  // Scroll highlighted citation line into view immediately after text content mounts (< 150ms)
  useEffect(() => {
    if (!highlightSpan || !preview) return;
    const raf = window.requestAnimationFrame(() => {
      highlightRowRef.current?.scrollIntoView({ block: 'center', behavior: 'auto' });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [highlightSpan, preview, previewAnchor?.token]);

  const fileKind: FileKind = selectedPath ? classifyFileKind(selectedPath) : 'text';
  const textLines = useMemo(
    () => (preview ? preview.content.replace(/\r\n/g, '\n').split('\n') : []),
    [preview],
  );

  const toggleGroup = (id: string) =>
    setCollapsedGroups((prev) => ({ ...prev, [id]: !prev[id] }));

  const iconForPath = (path: string) => {
    const kind = classifyFileKind(path);
    if (kind === 'image') return <ImageIcon size={12} style={{ color: 'var(--accent-iris-solid)' }} />;
    if (kind === 'table') return <FileSpreadsheet size={12} style={{ color: 'var(--accent-emerald-solid)' }} />;
    if (kind === 'html') return <Globe size={12} style={{ color: 'var(--accent-amber-solid)' }} />;
    if (path.endsWith('.md')) return <FileText size={12} style={{ color: 'var(--accent-cobalt-solid)' }} />;
    return <FileCode2 size={12} style={{ color: 'var(--fg-muted)' }} />;
  };

  return (
    <div className="flex h-full flex-col overflow-hidden" data-testid="workspace-preview-tab">
      {/* Upper Section: 3-Root Collapsible Asset Tree */}
      <div
        className="rev-scroll max-h-[38%] shrink-0 overflow-y-auto p-2.5"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="mb-1.5 flex items-center justify-between px-1">
          <span className="text-[11px] font-medium" style={{ color: 'var(--fg-muted)' }}>
            工作区与产物树 ({regularFiles.length})
          </span>
          <div className="flex items-center gap-1">
            {projectId && (
              <a
                href={getProjectArchiveUrl(projectId)}
                download
                title="一键打包下载全部工作区 ZIP"
                className="inline-flex items-center gap-1 rounded-[5px] px-1.5 py-0.5 text-[10.5px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{ color: 'var(--accent-cobalt-solid)' }}
              >
                <Archive size={11} />
                <span>ZIP</span>
              </a>
            )}
            <button
              type="button"
              onClick={onRefreshFiles}
              title="刷新文件树"
              className="rounded p-1 hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
            >
              <RefreshCw size={11} />
            </button>
          </div>
        </div>

        <div className="space-y-1.5">
          {groups.map((grp) => {
            const collapsed = Boolean(collapsedGroups[grp.id]);
            return (
              <div key={grp.id}>
                <button
                  type="button"
                  onClick={() => toggleGroup(grp.id)}
                  className="flex w-full items-center gap-1.5 rounded-[5px] px-1.5 py-1 text-left text-[11.5px] font-medium hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--fg-secondary)' }}
                >
                  {collapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
                  <FolderOpen size={12} style={{ color: 'var(--fg-muted)' }} />
                  <span className="font-mono">{grp.label}</span>
                  <span className="tabular-nums ml-auto font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                    {grp.entries.length}
                  </span>
                </button>

                {!collapsed && (
                  <div className="mt-0.5 space-y-0.5 pl-4">
                    {grp.entries.length === 0 ? (
                      <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
                        (空)
                      </div>
                    ) : (
                      grp.entries.map((entry) => {
                        const active = entry.path === selectedPath;
                        return (
                          <button
                            key={entry.path}
                            type="button"
                            onClick={() => {
                              setSelectedPath(entry.path);
                              setHighlightSpan(null);
                            }}
                            className="flex w-full items-center gap-1.5 rounded-[5px] px-2 py-1 text-left text-[11.5px] transition-colors hover:bg-[var(--hover-wash)]"
                            style={{
                              backgroundColor: active ? 'var(--bg-tonal-4)' : undefined,
                              color: active ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                            }}
                          >
                            {iconForPath(entry.path)}
                            <span className="min-w-0 flex-1 truncate font-mono" title={entry.path}>
                              {entry.path}
                            </span>
                            <span
                              className="tabular-nums shrink-0 font-mono text-[10px]"
                              style={{ color: 'var(--fg-placeholder)' }}
                            >
                              {entry.size_bytes >= 1024
                                ? `${(entry.size_bytes / 1024).toFixed(1)}K`
                                : `${entry.size_bytes}B`}
                            </span>
                          </button>
                        );
                      })
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Lower Section: Mini Omni Viewer */}
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {selectedPath && projectId ? (
          <>
            <div
              className="flex items-center justify-between gap-2 px-3 py-1.5 text-[11.5px]"
              style={{
                backgroundColor: 'var(--bg-tonal-1)',
                borderBottom: '1px solid var(--border-subtle)',
              }}
            >
              <div className="flex min-w-0 items-center gap-1.5">
                {iconForPath(selectedPath)}
                <span className="truncate font-mono font-medium" style={{ color: 'var(--fg-primary)' }}>
                  {selectedPath}
                </span>
                {highlightSpan && (
                  <span
                    data-testid="preview-highlight-badge"
                    className="tabular-nums shrink-0 rounded-[4px] px-1.5 py-0.5 font-mono text-[10px] font-semibold"
                    style={{
                      backgroundColor: 'var(--accent-cobalt-soft)',
                      border: '1px solid var(--accent-cobalt-border)',
                      color: 'var(--accent-cobalt-solid)',
                    }}
                  >
                    L{highlightSpan.start}
                    {highlightSpan.end !== highlightSpan.start ? `-L${highlightSpan.end}` : ''}
                  </span>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-1">
                {preview?.parsed_path && preview.parsed_path !== selectedPath && (
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedPath(preview.parsed_path!);
                      setHighlightSpan(null);
                    }}
                    className="rounded px-1.5 py-0.5 text-[10.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--accent-cobalt-solid)' }}
                  >
                    查看 .parsed
                  </button>
                )}
                <a
                  href={getProjectFileDownloadUrl(projectId, selectedPath)}
                  download
                  className="rounded p-1 hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--fg-muted)' }}
                  title="下载此文件"
                >
                  <Download size={12} />
                </a>
              </div>
            </div>

            <div className="min-h-0 flex-1 overflow-hidden">
              {fileKind === 'image' ? (
                <ImagePanZoomCanvas
                  src={getProjectFileDownloadUrl(projectId, selectedPath)}
                  alt={selectedPath}
                />
              ) : loading ? (
                <div className="flex h-full items-center justify-center gap-2 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                  <Loader2 size={14} className="animate-rev-spin" />
                  <span>加载文件预览…</span>
                </div>
              ) : error ? (
                <div className="p-4 text-[12px]" style={{ color: 'var(--accent-coral-solid)' }}>
                  {error}
                </div>
              ) : !preview ? null : fileKind === 'table' ? (
                <TabularViewer path={selectedPath} content={preview.content} />
              ) : fileKind === 'html' ? (
                <div className="flex h-full flex-col overflow-hidden">
                  <div
                    className="flex items-center justify-between px-3 py-1 text-[10.5px]"
                    style={{
                      backgroundColor: 'var(--accent-amber-soft)',
                      color: 'var(--accent-amber-solid)',
                      borderBottom: '1px solid var(--accent-amber-border)',
                    }}
                  >
                    <span>安全沙箱预览 · iframe sandbox=&quot;allow-scripts&quot;（禁同源与外联）</span>
                  </div>
                  <iframe
                    title={`HTML Preview: ${selectedPath}`}
                    sandbox="allow-scripts"
                    srcDoc={preview.content}
                    className="h-full w-full flex-1 border-0 bg-white"
                  />
                </div>
              ) : (
                /* Line-Numbered Code & Markdown Viewer with Citation Highlighting */
                <div
                  className="rev-scroll h-full overflow-auto"
                  style={{ backgroundColor: 'var(--bg-tonal-0)' }}
                >
                  <div className="font-mono-code min-w-full w-max py-2">
                    {textLines.map((line, idx) => {
                      const lineNo = idx + 1;
                      const isHighlighted =
                        highlightSpan !== null &&
                        lineNo >= highlightSpan.start &&
                        lineNo <= highlightSpan.end;
                      const isFirstHighlighted =
                        highlightSpan !== null && lineNo === highlightSpan.start;

                      return (
                        <div
                          key={lineNo}
                          ref={isFirstHighlighted ? highlightRowRef : undefined}
                          data-line-no={lineNo}
                          data-highlighted={isHighlighted ? 'true' : undefined}
                          className="flex items-stretch"
                          style={{
                            backgroundColor: isHighlighted
                              ? 'var(--accent-cobalt-soft)'
                              : undefined,
                            borderLeft: isHighlighted
                              ? '2px solid var(--accent-cobalt-solid)'
                              : '2px solid transparent',
                          }}
                        >
                          <span
                            className="tabular-nums sticky left-0 shrink-0 select-none px-2 text-right text-[11px]"
                            style={{
                              width: '44px',
                              backgroundColor: isHighlighted
                                ? 'color-mix(in srgb, var(--accent-cobalt-soft) 75%, var(--bg-tonal-0))'
                                : 'var(--bg-tonal-0)',
                              color: isHighlighted
                                ? 'var(--accent-cobalt-solid)'
                                : 'var(--fg-placeholder)',
                              borderRight: '1px solid var(--border-subtle)',
                            }}
                          >
                            {lineNo}
                          </span>
                          <span
                            className="whitespace-pre px-3"
                            style={{
                              color: isHighlighted ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                            }}
                          >
                            {line || ' '}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          </>
        ) : (
          <div className="flex h-full items-center justify-center p-6 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
            点击上方任意工作区文件、解析文档或沙箱产物以原位检视。
          </div>
        )}
      </div>
    </div>
  );
}
