import { useEffect, useState } from 'react';
import {
  AlertCircle,
  Download,
  ExternalLink,
  FileText,
  Loader2,
  RefreshCw,
  Sparkles,
} from 'lucide-react';
import { fetchProjectPdfBlob, getProjectFileDownloadUrl, getProjectFileRawUrl, isAbortError } from '@/api/client';
import { SafeMarkdown } from '@/components/chat/SafeMarkdown';
import type { FilePreviewResponse } from '@/types/api';

interface PdfDualViewerProps {
  projectId: string;
  preview: FilePreviewResponse;
  onRefresh: () => void;
}

/**
 * Dual-Mode PDF Viewer (USR-11):
 * - Default view renders the downloaded PDF through a local object URL.
 * - Secondary tab switches to AI-parsed Markdown respecting unified ParseStatus:
 *   'ready' -> SafeMarkdown, 'queued' -> calm parsing status, 'failed' -> clear error.
 */
export function PdfDualViewer({ projectId, preview, onRefresh }: PdfDualViewerProps) {
  const [viewMode, setViewMode] = useState<'pdf' | 'markdown'>('pdf');

  const rawUrl = preview.inline_url || getProjectFileRawUrl(projectId, preview.path);
  const downloadUrl = getProjectFileDownloadUrl(projectId, preview.path);
  const [document, setDocument] = useState<{ rawUrl: string; etag: string; objectUrl: string | null } | null>(null);
  const etag = preview.etag;
  const currentDocument = document?.rawUrl === rawUrl && document.etag === etag ? document : null;

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;
    async function load() {
      try {
        const pdf = await fetchProjectPdfBlob(rawUrl, controller.signal);
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(pdf);
        setDocument({ rawUrl, etag, objectUrl });
      } catch (error) {
        if (!controller.signal.aborted && !isAbortError(error)) {
          setDocument({ rawUrl, etag, objectUrl: null });
        }
      }
    }
    void load();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [rawUrl, etag]);

  return (
    <div data-testid="pdf-dual-viewer" className="flex h-full flex-col overflow-hidden">
      {/* Top Segmented Switch: 原件 PDF | AI 解析 Markdown */}
      <div
        className="flex shrink-0 items-center justify-between gap-2 px-4 py-2"
        style={{
          backgroundColor: 'var(--bg-rail)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div
          className="inline-flex rounded-[9px] p-0.5 text-[12px]"
          style={{ backgroundColor: 'var(--bg-subtle)' }}
        >
          <button
            type="button"
            data-testid="pdf-mode-original-btn"
            onClick={() => setViewMode('pdf')}
            className="inline-flex items-center gap-1.5 rounded-[7px] px-2.5 py-1 font-medium transition-colors hover:bg-[var(--hover-wash)]"
            style={{
              backgroundColor: viewMode === 'pdf' ? 'var(--bg-surface)' : undefined,
              color: viewMode === 'pdf' ? 'var(--fg-primary)' : 'var(--fg-muted)',
              boxShadow: viewMode === 'pdf' ? 'var(--shadow-card)' : 'none',
            }}
          >
            <FileText size={12} />
            <span>原件 PDF</span>
          </button>
          <button
            type="button"
            data-testid="pdf-mode-markdown-btn"
            onClick={() => setViewMode('markdown')}
            className="inline-flex items-center gap-1.5 rounded-[7px] px-2.5 py-1 font-medium transition-colors hover:bg-[var(--hover-wash)]"
            style={{
              backgroundColor: viewMode === 'markdown' ? 'var(--bg-surface)' : undefined,
              color: viewMode === 'markdown' ? 'var(--fg-primary)' : 'var(--fg-muted)',
              boxShadow: viewMode === 'markdown' ? 'var(--shadow-card)' : 'none',
            }}
          >
            <Sparkles size={12} />
            <span>AI 解析 Markdown</span>
            {preview.parse_status === 'queued' && (
              <Loader2 size={11} className="animate-rev-spin" />
            )}
          </button>
        </div>

        <div className="flex items-center gap-1.5 text-[12px]">
          <a
            href={rawUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2 transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            title="在新标签页中打开 PDF"
          >
            <ExternalLink size={12} />
            <span>新窗口</span>
          </a>
          <a
            href={downloadUrl}
            download
            className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2 transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            title="下载原件 PDF"
          >
            <Download size={12} />
            <span>下载</span>
          </a>
        </div>
      </div>

      {/* Content Area */}
      {currentDocument?.objectUrl && (
        <iframe
          data-testid="pdf-native-iframe"
          title={preview.path}
          src={currentDocument.objectUrl}
          hidden={viewMode !== 'pdf'}
          className="min-h-0 flex-1 border-0"
          style={{ backgroundColor: 'var(--bg-code)' }}
        />
      )}
      {viewMode === 'pdf' && !currentDocument?.objectUrl && (
        <div role="status" className="p-6 text-[13px] text-[var(--fg-muted)]">
          {currentDocument ? '无法加载 PDF 预览。请在新标签页打开或下载原件。' : '正在加载 PDF…'}
        </div>
      )}
      {viewMode === 'markdown' && (
        <div
          data-testid="pdf-parsed-markdown-view"
          className="rev-scroll min-h-0 flex-1 overflow-y-auto px-6 py-5"
        >
          {preview.parse_status === 'ready' && preview.parsed_content ? (
            <div className="mx-auto max-w-[720px]">
              <SafeMarkdown content={preview.parsed_content} />
            </div>
          ) : preview.parse_status === 'queued' ? (
            <div className="mx-auto flex max-w-[420px] flex-col items-center justify-center py-16 text-center">
              <Loader2
                size={22}
                className="animate-rev-spin"
                style={{ color: 'var(--accent-cobalt-solid)' }}
              />
              <div className="mt-3 text-[13.5px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                正在后台解析 PDF 文本与排版结构
              </div>
              <p className="mt-1 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                解析完成后将自动同步更新，你也可以先切回「原件 PDF」阅读。
              </p>
              <button
                type="button"
                onClick={onRefresh}
                className="mt-4 inline-flex h-8 items-center gap-1.5 rounded-[8px] px-3 text-[12px] transition-colors hover:bg-[var(--hover-wash-strong)]"
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <RefreshCw size={12} />
                <span>立即检查解析状态</span>
              </button>
            </div>
          ) : preview.parse_status === 'failed' ? (
            <div
              className="mx-auto max-w-[520px] rounded-[14px] p-4"
              style={{
                backgroundColor: 'var(--accent-coral-soft)',
                color: 'var(--accent-coral-solid)',
              }}
            >
              <div className="flex items-center gap-2 text-[13px] font-medium">
                <AlertCircle size={15} />
                <span>PDF 文本解析失败</span>
              </div>
              <p className="mt-1.5 text-[12px] opacity-90">
                {preview.parse_error || '无法从该 PDF 提取文本，请切换至「原件 PDF」查看。'}
              </p>
            </div>
          ) : (
            <div className="mx-auto max-w-[420px] py-16 text-center text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
              当前文档尚未生成 AI 解析文本，请切换至「原件 PDF」查阅。
            </div>
          )}
        </div>
      )}
    </div>
  );
}
