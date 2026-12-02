import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Loader2, RefreshCw, Save, X } from 'lucide-react';
import { ReverieApiError } from '@/api/client';
import type { FilePreviewResponse, FileUpdateResponse } from '@/types/api';

interface InlineFileEditorProps {
  projectId: string;
  preview: FilePreviewResponse;
  wordWrap: boolean;
  externalUpdateDetected: boolean;
  onSave: (
    projectId: string,
    path: string,
    content: string,
    expectedEtag?: string | null,
  ) => Promise<FileUpdateResponse>;
  onReloadLatest: (full?: boolean) => Promise<void>;
  onSaved: (updated: FileUpdateResponse, nextContent: string) => void;
  onExitEdit: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

/**
 * ETag-protected Inline File Editor (USR-02):
 * - Monospace editing with Tab=2-space indent, Ctrl/Cmd+S save, dirty indicator.
 * - Handles truncated previews by prompting explicit full load (?full=true) before saving.
 * - Handles HTTP 412 precondition_failed cleanly with "重新加载最新内容" vs "强制覆盖保存".
 */
export function InlineFileEditor({
  projectId,
  preview,
  wordWrap,
  externalUpdateDetected,
  onSave,
  onReloadLatest,
  onSaved,
  onExitEdit,
  onDirtyChange,
}: InlineFileEditorProps) {
  const [draft, setDraft] = useState(preview.content);
  const [saving, setSaving] = useState(false);
  const [loadingFull, setLoadingFull] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<{ currentEtag: string | null } | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const isDirty = draft !== preview.content;

  // Sync draft when switching files or after reloading non-dirty content
  const prevPathEtagRef = useRef(`${preview.path}:${preview.etag}:${preview.truncated}`);
  useEffect(() => {
    const sig = `${preview.path}:${preview.etag}:${preview.truncated}`;
    if (sig !== prevPathEtagRef.current) {
      prevPathEtagRef.current = sig;
      setDraft(preview.content);
      setConflict(null);
      setSaveError(null);
    }
  }, [preview.path, preview.etag, preview.truncated, preview.content]);

  useEffect(() => {
    onDirtyChange?.(isDirty);
    return () => onDirtyChange?.(false);
  }, [isDirty, onDirtyChange]);

  const executeSave = async (overrideEtag?: string | null) => {
    if (saving || preview.truncated) return;
    setSaving(true);
    setSaveError(null);
    try {
      const etagToSend = overrideEtag !== undefined ? overrideEtag : preview.etag || undefined;
      const updated = await onSave(projectId, preview.path, draft, etagToSend);
      setConflict(null);
      onSaved(updated, draft);
    } catch (err) {
      if (
        err instanceof ReverieApiError &&
        (err.status === 412 || err.code === 'precondition_failed')
      ) {
        const currentEtag =
          typeof err.details?.current_etag === 'string' ? err.details.current_etag : null;
        setConflict({ currentEtag });
      } else {
        setSaveError(err instanceof Error ? err.message : '保存文件失败');
      }
    } finally {
      setSaving(false);
    }
  };

  const handleLoadFull = async () => {
    setLoadingFull(true);
    setSaveError(null);
    try {
      await onReloadLatest(true);
    } finally {
      setLoadingFull(false);
    }
  };

  const handleExit = () => {
    if (isDirty) {
      const ok = window.confirm('当前文件有未保存的修改，确定放弃并退出编辑吗？');
      if (!ok) return;
    }
    onExitEdit();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      void executeSave();
      return;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      const target = e.currentTarget;
      const start = target.selectionStart;
      const end = target.selectionEnd;
      const next = `${draft.slice(0, start)}  ${draft.slice(end)}`;
      setDraft(next);
      window.requestAnimationFrame(() => {
        if (textareaRef.current) {
          textareaRef.current.selectionStart = start + 2;
          textareaRef.current.selectionEnd = start + 2;
        }
      });
    }
  };

  return (
    <div data-testid="inline-file-editor" className="flex h-full flex-col overflow-hidden">
      {/* Editor Status & Actions Strip */}
      <div
        className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-4 py-2 text-[12px]"
        style={{
          backgroundColor: 'var(--bg-rail)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="flex items-center gap-2">
          <span
            className="inline-flex items-center gap-1.5 font-medium"
            style={{ color: 'var(--fg-primary)' }}
          >
            <span
              className="h-2 w-2 rounded-full"
              style={{
                backgroundColor: isDirty
                  ? 'var(--accent-amber-solid)'
                  : 'var(--accent-emerald-solid)',
              }}
            />
            <span>{isDirty ? '未保存修改' : '编辑模式'}</span>
          </span>
          <span className="tabular-nums text-[11px]" style={{ color: 'var(--fg-muted)' }}>
            Ctrl/Cmd+S 保存
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {preview.truncated ? (
            <button
              type="button"
              data-testid="editor-load-full-btn"
              disabled={loadingFull}
              onClick={() => void handleLoadFull()}
              className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2.5 text-[12px] font-medium text-white disabled:opacity-50"
              style={{ backgroundColor: 'var(--accent-amber-solid)' }}
            >
              {loadingFull ? (
                <Loader2 size={12} className="animate-rev-spin" />
              ) : (
                <RefreshCw size={12} />
              )}
              <span>加载完整内容以编辑</span>
            </button>
          ) : (
            <button
              type="button"
              data-testid="editor-save-btn"
              disabled={saving || !isDirty}
              onClick={() => void executeSave()}
              className="inline-flex h-7 items-center gap-1 rounded-[7px] px-3 text-[12px] font-medium text-white transition-opacity hover:opacity-95 disabled:opacity-45"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            >
              {saving ? <Loader2 size={12} className="animate-rev-spin" /> : <Save size={12} />}
              <span>{saving ? '保存中…' : '保存'}</span>
            </button>
          )}
          <button
            type="button"
            data-testid="editor-exit-btn"
            onClick={handleExit}
            className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2.5 text-[12px] transition-colors hover:bg-[var(--hover-wash-strong)]"
            style={{ color: 'var(--fg-secondary)' }}
          >
            <X size={12} />
            <span>退出编辑</span>
          </button>
        </div>
      </div>

      {/* Truncation Warning Banner */}
      {preview.truncated && (
        <div
          className="flex shrink-0 items-center justify-between gap-2 px-4 py-2 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            color: 'var(--accent-amber-solid)',
            borderBottom: '1px solid var(--border-subtle)',
          }}
        >
          <span className="flex items-center gap-1.5">
            <AlertTriangle size={13} />
            <span>当前仅载入了预览截断片段，为防内容丢失，请先加载完整文件后再编辑保存。</span>
          </span>
        </div>
      )}

      {/* External Update Notice when dirty */}
      {externalUpdateDetected && !conflict && (
        <div
          data-testid="editor-external-change-banner"
          className="flex shrink-0 items-center justify-between gap-2 px-4 py-2 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-cobalt-soft)',
            color: 'var(--accent-cobalt-solid)',
            borderBottom: '1px solid var(--border-subtle)',
          }}
        >
          <span>检测到文件在外部已被更新（保留了你的本地修改）。</span>
          <button
            type="button"
            onClick={() => void onReloadLatest(true)}
            className="rounded-[6px] px-2 py-0.5 text-[11.5px] font-medium underline"
          >
            重新加载最新内容
          </button>
        </div>
      )}

      {/* HTTP 412 ETag Conflict Banner */}
      {conflict && (
        <div
          data-testid="editor-conflict-banner"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-coral-soft)',
            color: 'var(--accent-coral-solid)',
            borderBottom: '1px solid var(--border-subtle)',
          }}
        >
          <span className="flex items-center gap-1.5 font-medium">
            <AlertTriangle size={14} />
            <span>保存冲突（412）：文件自你打开后已被外部修改，请选择处理方式</span>
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="editor-conflict-reload-btn"
              onClick={() => {
                setConflict(null);
                void onReloadLatest(true);
              }}
              className="h-7 rounded-[7px] px-2.5 text-[11.5px] font-medium transition-colors"
              style={{
                backgroundColor: 'var(--bg-surface)',
                color: 'var(--fg-primary)',
              }}
            >
              重新加载最新内容
            </button>
            <button
              type="button"
              data-testid="editor-conflict-overwrite-btn"
              disabled={saving}
              onClick={() => void executeSave(conflict.currentEtag)}
              className="h-7 rounded-[7px] px-2.5 text-[11.5px] font-medium text-white"
              style={{ backgroundColor: 'var(--accent-coral-solid)' }}
            >
              强制覆盖保存
            </button>
          </div>
        </div>
      )}

      {saveError && (
        <div
          className="shrink-0 px-4 py-1.5 text-[12px]"
          style={{
            backgroundColor: 'var(--accent-coral-soft)',
            color: 'var(--accent-coral-solid)',
          }}
        >
          {saveError}
        </div>
      )}

      {/* Monospace Editing Area */}
      <textarea
        ref={textareaRef}
        data-testid="inline-file-textarea"
        value={draft}
        readOnly={preview.truncated}
        spellCheck={false}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={handleKeyDown}
        className={`font-mono-code rev-scroll min-h-0 flex-1 resize-none border-0 p-4 text-[13px] leading-[1.68] outline-none ${
          wordWrap ? 'whitespace-pre-wrap break-words' : 'whitespace-pre overflow-x-auto'
        }`}
        style={{
          backgroundColor: 'var(--bg-code)',
          color: 'var(--fg-primary)',
        }}
      />
    </div>
  );
}
