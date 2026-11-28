import { useRef, useState } from 'react';
import {
  ArrowUpRight,
  Database,
  Download,
  FileText,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { getProjectArchiveUrl } from '@/api/client';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';

/**
 * Project Knowledge Base & Hybrid RAG Debugger Modal (§4.1 #1).
 * Supports document upload (auto-parse), one-click /kb/index, and live RRF + Rerank 4-score debug search.
 */
export function KbModal() {
  const { kbModalOpen, setKbModalOpen, openFilePreview, showToast } = useUiStore();
  const {
    projects,
    activeProjectId,
    filesByProject,
    indexingKb,
    lastKbIndex,
    kbSearching,
    kbSearchResults,
    uploadFile,
    deleteFile,
    indexProjectKb,
    searchProjectKb,
  } = useProjectStore();

  const [query, setQuery] = useState('');
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  if (!kbModalOpen || !activeProjectId) return null;

  const project = projects.find((p) => p.id === activeProjectId) ?? null;
  const files = (filesByProject[activeProjectId] ?? []).filter((f) => !f.is_dir);

  const handleUploadFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    try {
      for (const file of Array.from(fileList)) {
        await uploadFile(activeProjectId, file, true);
      }
      showToast(`已上传并解析 ${fileList.length} 个文件`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '文档上传失败', 'error');
    } finally {
      setUploading(false);
    }
  };

  const handleIndex = async () => {
    try {
      const res = await indexProjectKb(activeProjectId);
      showToast(
        `Hybrid RAG 索引构建完成：${res.docs_indexed} 篇文档 · ${res.chunks_indexed} 个语义块`,
        'success',
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : '索引构建失败', 'error');
    }
  };

  const handleSearch = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!query.trim()) return;
    try {
      await searchProjectKb(activeProjectId, query.trim(), 6);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '知识库检索失败', 'error');
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"
      onClick={() => setKbModalOpen(false)}
    >
      <div
        data-testid="kb-modal"
        className="optical-card flex max-h-[84vh] w-full max-w-[760px] flex-col overflow-hidden rounded-[14px]"
        style={{ boxShadow: 'var(--shadow-popover)' }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between gap-3 px-5 py-3.5"
          style={{ borderBottom: '1px solid var(--border-subtle)' }}
        >
          <div className="flex items-center gap-2.5">
            <Database size={16} style={{ color: 'var(--accent-emerald-solid)' }} />
            <div>
              <h2 className="text-[14.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
                项目知识库与 Hybrid RAG 检索调试台
              </h2>
              <p className="text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                {project?.name} ·{' '}
                {project?.rag_enabled
                  ? 'Hybrid RAG 已激活（Dense Vector + FTS5 + RRF + Rerank）'
                  : '当前仅基础自主检索（点击下方按钮构建 Hybrid RAG 索引）'}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={() => setKbModalOpen(false)}
            className="rounded p-1 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="关闭知识库弹窗"
          >
            <X size={15} />
          </button>
        </div>

        {/* Body */}
        <div className="rev-scroll grid flex-1 grid-cols-1 gap-4 overflow-y-auto p-5 md:grid-cols-[260px_1fr]">
          {/* Left Column: Upload & Index */}
          <div className="space-y-3">
            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                void handleUploadFiles(e.dataTransfer.files);
              }}
              className="flex flex-col items-center justify-center rounded-[10px] p-4 text-center transition-colors"
              style={{
                backgroundColor: dragOver ? 'var(--accent-cobalt-soft)' : 'var(--bg-tonal-0)',
                border: `1px dashed ${dragOver ? 'var(--accent-cobalt-solid)' : 'var(--border-strong)'}`,
              }}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                onChange={(e) => void handleUploadFiles(e.target.files)}
                className="hidden"
              />
              <Upload size={18} style={{ color: 'var(--accent-cobalt-solid)' }} />
              <div className="mt-1.5 text-[12px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                拖拽上传 .pdf / .md / .docx
              </div>
              <button
                type="button"
                disabled={uploading}
                onClick={() => fileInputRef.current?.click()}
                className="mt-2 rounded-[6px] px-2.5 py-1 text-[11.5px] font-medium transition-colors hover:bg-[var(--bg-tonal-4)]"
                style={{
                  backgroundColor: 'var(--bg-tonal-3)',
                  border: '1px solid var(--border-card)',
                  color: 'var(--fg-secondary)',
                }}
              >
                {uploading ? '上传并解析中…' : '选择本地文档'}
              </button>
            </div>

            <button
              type="button"
              disabled={indexingKb}
              onClick={() => void handleIndex()}
              data-testid="kb-index-btn"
              className="flex h-9 w-full items-center justify-center gap-1.5 rounded-[8px] text-[12.5px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-55"
              style={{
                backgroundColor: 'var(--accent-emerald-solid)',
                boxShadow: 'var(--bevel-specular)',
              }}
            >
              {indexingKb ? (
                <Loader2 size={13} className="animate-rev-spin" />
              ) : (
                <RefreshCw size={13} />
              )}
              <span>{indexingKb ? '正在增量构建索引…' : '构建 / 增量更新 RAG 索引'}</span>
            </button>

            {lastKbIndex && (
              <div
                className="tabular-nums rounded-[8px] px-3 py-2 font-mono text-[11px]"
                style={{
                  backgroundColor: 'var(--accent-emerald-soft)',
                  border: '1px solid var(--accent-emerald-border)',
                  color: 'var(--accent-emerald-solid)',
                }}
              >
                最近索引：{lastKbIndex.docs_indexed} docs · {lastKbIndex.chunks_indexed} chunks
              </div>
            )}

            {/* Workspace Files Compact List */}
            <div>
              <div className="mb-1.5 flex items-center justify-between text-[11.5px]">
                <span style={{ color: 'var(--fg-muted)' }}>工作区文档 ({files.length})</span>
                <a
                  href={getProjectArchiveUrl(activeProjectId)}
                  download
                  className="inline-flex items-center gap-1 text-[11px] hover:underline"
                  style={{ color: 'var(--accent-cobalt-solid)' }}
                >
                  <Download size={10} />
                  <span>打包 ZIP</span>
                </a>
              </div>
              <div className="rev-scroll max-h-[220px] space-y-1 overflow-y-auto">
                {files.map((f) => (
                  <div
                    key={f.path}
                    className="group flex items-center gap-1.5 rounded-[6px] px-2 py-1 text-[11.5px]"
                    style={{ backgroundColor: 'var(--bg-tonal-0)' }}
                  >
                    <FileText size={11} className="shrink-0" style={{ color: 'var(--fg-muted)' }} />
                    <button
                      type="button"
                      onClick={() => {
                        setKbModalOpen(false);
                        openFilePreview(f.path);
                      }}
                      className="min-w-0 flex-1 truncate text-left font-mono hover:underline"
                      style={{ color: 'var(--fg-secondary)' }}
                    >
                      {f.path}
                    </button>
                    <button
                      type="button"
                      onClick={() => void deleteFile(activeProjectId, f.path)}
                      className="opacity-0 group-hover:opacity-100 rounded p-0.5 hover:bg-[var(--hover-wash)]"
                      style={{ color: 'var(--fg-muted)' }}
                      title="删除文件"
                    >
                      <Trash2 size={11} />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Right Column: Hybrid Search 4-Score Debugger */}
          <div className="flex min-h-0 flex-col space-y-3">
            <form onSubmit={handleSearch} className="flex items-center gap-2">
              <div
                className="flex h-9 flex-1 items-center gap-2 rounded-[8px] px-3"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-card)',
                }}
              >
                <Search size={13} style={{ color: 'var(--fg-placeholder)' }} />
                <input
                  type="text"
                  data-testid="kb-search-input"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="输入检索 Query，实时查看 Vector / FTS / RRF / Rerank 四维分数…"
                  className="w-full bg-transparent text-[12.5px] outline-none placeholder:text-[var(--fg-placeholder)]"
                />
              </div>
              <button
                type="submit"
                disabled={kbSearching || !query.trim()}
                data-testid="kb-search-submit"
                className="h-9 rounded-[8px] px-3.5 text-[12.5px] font-medium text-white disabled:opacity-45"
                style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
              >
                {kbSearching ? '检索中…' : '调试检索'}
              </button>
            </form>

            <div className="rev-scroll flex-1 space-y-2 overflow-y-auto pr-0.5">
              {kbSearchResults.length === 0 ? (
                <div
                  className="flex h-48 items-center justify-center rounded-[10px] p-4 text-center text-[12px]"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-subtle)',
                    color: 'var(--fg-placeholder)',
                  }}
                >
                  构建索引后输入关键词（如「Prefix Cache」「Event Sourcing」「RRF」），即可查看四维召回打分并一键定位原文行段。
                </div>
              ) : (
                kbSearchResults.map((cit, idx) => (
                  <div
                    key={cit.chunk_id}
                    data-testid="kb-citation-card"
                    className="rounded-[10px] p-3"
                    style={{
                      backgroundColor: 'var(--bg-tonal-0)',
                      border: '1px solid var(--border-card)',
                    }}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5 font-mono text-[11.5px]">
                        <span
                          className="tabular-nums rounded px-1 py-0.5 text-[10px] font-semibold"
                          style={{
                            backgroundColor: 'var(--accent-cobalt-soft)',
                            color: 'var(--accent-cobalt-solid)',
                          }}
                        >
                          #{idx + 1}
                        </span>
                        <span className="truncate font-medium" style={{ color: 'var(--fg-primary)' }}>
                          {cit.doc_name}
                        </span>
                        <span className="tabular-nums shrink-0" style={{ color: 'var(--fg-muted)' }}>
                          L{cit.start_line}-L{cit.end_line}
                        </span>
                      </div>

                      <button
                        type="button"
                        onClick={() => {
                          setKbModalOpen(false);
                          openFilePreview(cit.parsed_path, cit.start_line, cit.end_line);
                        }}
                        className="inline-flex shrink-0 items-center gap-0.5 rounded-[5px] px-2 py-0.5 text-[11px] font-medium hover:bg-[var(--hover-wash)]"
                        style={{ color: 'var(--accent-cobalt-solid)' }}
                      >
                        <span>定位原文</span>
                        <ArrowUpRight size={11} />
                      </button>
                    </div>

                    {/* Four-Dimensional Score Chips */}
                    <div className="tabular-nums mt-2 flex flex-wrap gap-1.5 font-mono text-[10.5px]">
                      <span
                        className="rounded-[4px] px-1.5 py-0.5"
                        style={{
                          backgroundColor: 'var(--bg-tonal-3)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        Vector {cit.vector_score.toFixed(3)}
                      </span>
                      <span
                        className="rounded-[4px] px-1.5 py-0.5"
                        style={{
                          backgroundColor: 'var(--bg-tonal-3)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        FTS {cit.fts_score.toFixed(3)}
                      </span>
                      <span
                        className="rounded-[4px] px-1.5 py-0.5"
                        style={{
                          backgroundColor: 'var(--accent-cobalt-soft)',
                          color: 'var(--accent-cobalt-solid)',
                        }}
                      >
                        RRF {cit.rrf_score.toFixed(4)}
                      </span>
                      <span
                        className="rounded-[4px] px-1.5 py-0.5 font-semibold"
                        style={{
                          backgroundColor: 'var(--accent-emerald-soft)',
                          color: 'var(--accent-emerald-solid)',
                        }}
                      >
                        Rerank {cit.rerank_score.toFixed(3)}
                      </span>
                    </div>

                    <p
                      className="mt-2 line-clamp-3 text-[12px] leading-[1.55]"
                      style={{ color: 'var(--fg-secondary)' }}
                    >
                      {cit.snippet}
                    </p>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
