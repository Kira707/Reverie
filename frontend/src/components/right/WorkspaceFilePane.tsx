import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Code2,
  Copy,
  Database,
  Download,
  Eye,
  FileArchive,
  FilePlus2,
  FolderPlus,
  Loader2,
  MoreVertical,
  PanelRight,
  Pencil,
  RotateCw,
  Trash2,
  Upload,
  WrapText,
  X,
} from 'lucide-react';
import {
  getProjectFileDownloadUrl,
  getProjectFileRawUrl,
  isAbortError,
  previewProjectFileApi,
  waitForRequest,
} from '@/api/client';
import { SafeMarkdown } from '@/components/chat/SafeMarkdown';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { FilePreviewResponse, FileTreeNode } from '@/types/api';
import { FileTypeIcon } from './FileTypeIcon';
import { InlineFileEditor } from './InlineFileEditor';
import type { FilePreviewRequest } from './filePreviewRequest';
import { PdfDualViewer } from './PdfDualViewer';
import { ProjectSkillReview } from './ProjectSkills';
import { splitSourceLines, VirtualizedCodeViewer } from './VirtualizedCodeViewer';

interface WorkspaceFilePaneProps {
  previewRequest: FilePreviewRequest;
  projectId: string | null;
  projectName: string;
  activeFilePath: string | null;
  highlightSpan: { start: number; end: number } | null;
}

function isImagePath(p: string): boolean {
  return /\.(png|jpg|jpeg|gif|webp|svg)$/i.test(p);
}

function isMarkdownPath(p: string): boolean {
  return /\.(md|markdown|mdx)$/i.test(p);
}

const PROJECT_SKILL_DOCUMENT = /^\.reverie\/skills\/[a-z0-9-]+\/SKILL\.md$/;

function isHtmlPath(p: string): boolean {
  return /\.(html|htm)$/i.test(p);
}

function isCsvPath(p: string): boolean {
  return /\.(csv|tsv)$/i.test(p);
}

function parseDelimitedRows(content: string, delimiter: string): string[][] {
  return content
    .replace(/\r\n/g, '\n')
    .split('\n')
    .filter((line) => line.trim().length > 0)
    .slice(0, 200)
    .map((line) => line.split(delimiter).map((c) => c.trim().replace(/^"|"$/g, '')));
}

const GENERATED_DIRECTORIES = new Set(['.parsed', '.artifacts']);

function hasUserFiles(nodes: FileTreeNode[]): boolean {
  return nodes.some((node) => node.is_dir
    ? !GENERATED_DIRECTORIES.has(node.path) && hasUserFiles(node.children)
    : !node.is_example);
}

/**
 * Split-Pane Workspace File Viewer strictly aligned with Reference Image 3:
 * - Secondary breadcrumb & single-file action bar (Project > dir > file | ⋮ / Refresh / Toggle Right Tree)
 * - Left pane: pure white (light) / pure black (dark) code viewer with muted line numbers & syntax highlighting
 * - Middle: hairline draggable splitter
 * - Right pane: real nested workspace FileTreeNode[] with semantic color icons, drag-upload, create/rename/delete
 */
export function WorkspaceFilePane({
  previewRequest,
  projectId,
  projectName,
  activeFilePath,
  highlightSpan,
}: WorkspaceFilePaneProps) {
  const {
    fileTreeByProject,
    fileRefreshNonceByProject,
    kbStatusByProject,
    indexingKb,
    fetchFiles,
    fetchKbStatus,
    indexProjectKb,
    clearProjectKb,
    uploadFile,
    createFileOrDir,
    updateFileContent,
    renameFileOrDir,
    deleteFile,
  } = useProjectStore();
  const {
    rightFileTreeOpen,
    wordWrap,
    toggleRightFileTree,
    toggleWordWrap,
    openFileTab,
    showToast,
  } = useUiStore();

  const fileTree = useMemo(
    () => (projectId ? (fileTreeByProject[projectId] ?? []) : []),
    [projectId, fileTreeByProject],
  );
  const emptyWorkspace = Boolean(projectId && fileTreeByProject[projectId] && !hasUserFiles(fileTree));
  const fileRefreshNonce = projectId ? (fileRefreshNonceByProject[projectId] ?? 0) : 0;

  const [treeWidth, setTreeWidth] = useState(235);
  const [draggingSplit, setDraggingSplit] = useState(false);

  const [previewState, setPreviewState] = useState<{
    projectId: string;
    path: string;
    requestId: number;
    data?: FilePreviewResponse;
    error?: string;
  } | null>(null);
  const activePreview = useRef<{ projectId: string | null; path: string | null }>({
    projectId, path: activeFilePath,
  });
  const currentPreview = previewState?.projectId === projectId && previewState?.path === activeFilePath
    ? previewState
    : null;
  const preview = currentPreview?.data ?? null;
  const previewError = currentPreview?.error ?? null;
  const loadingPreview = Boolean(projectId && activeFilePath && !preview && !previewError);
  const [mdMode, setMdMode] = useState<'rendered' | 'source'>('source');
  const citationRequest = useUiStore((state) => state.previewAnchor?.path === activeFilePath
    ? state.previewAnchor.token
    : undefined);
  const citationStart = highlightSpan?.start;
  const citationEnd = highlightSpan?.end;
  const citationSpan = useMemo(() => citationStart === undefined ? null : ({
    start: citationStart,
    end: citationEnd ?? citationStart,
    request: citationRequest,
  }), [citationStart, citationEnd, citationRequest]);
  const [isEditing, setIsEditing] = useState(false);
  const [editorDirty, setEditorDirty] = useState(false);
  const [externalUpdateDetected, setExternalUpdateDetected] = useState(false);
  const [kbPanelOpen, setKbPanelOpen] = useState(false);
  const kbStatus = projectId ? (kbStatusByProject[projectId] ?? null) : null;

  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [copiedFile, setCopiedFile] = useState(false);
  const [expandedDirs, setExpandedDirs] = useState<Record<string, boolean>>({});
  const [selectedDirPath, setSelectedDirPath] = useState('');
  const [dragOverTree, setDragOverTree] = useState(false);
  const [dragOverDirPath, setDragOverDirPath] = useState<string | null>(null);

  const [creatingKind, setCreatingKind] = useState<'file' | 'dir' | null>(null);
  const [createDraft, setCreateDraft] = useState('');

  const [renamingPath, setRenamingPath] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');

  const moreRef = useRef<HTMLDivElement | null>(null);
  const splitContainerRef = useRef<HTMLDivElement | null>(null);
  const fileUploadInputRef = useRef<HTMLInputElement | null>(null);
  const uploadDirectoryRef = useRef('');

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  const loadPreview = useCallback(async (
    pid: string, path: string, full = false, lines?: { start: number; end: number },
  ) => {
    if (activePreview.current.projectId !== pid || activePreview.current.path !== path) return;
    const request = previewRequest.begin(`${pid}\0${path}`);
    const identity = { projectId: pid, path, requestId: request.id };
    const isCurrent = () => (
      request.isCurrent() &&
      activePreview.current.projectId === pid && activePreview.current.path === path
    );
    setPreviewState((previous) => (
      previous?.projectId === pid && previous.path === path && previous.data?.preview_kind === 'pdf'
        ? { ...identity, data: previous.data }
        : identity
    ));
    try {
      const data: FilePreviewResponse = isImagePath(path) ? {
        path,
        content: '',
        size_bytes: 0,
        truncated: false,
        preview_kind: 'image',
        editable: false,
        etag: '',
        inline_url: getProjectFileRawUrl(pid, path),
        parsed_path: null,
        parse_status: 'none',
        parse_error: null,
        parsed_content: null,
      } : await waitForRequest(
        previewProjectFileApi(pid, path, full || PROJECT_SKILL_DOCUMENT.test(path), lines, request.signal),
        request.viewSignal,
      );
      if (isCurrent()) {
        setPreviewState({ ...identity, data });
        setExternalUpdateDetected(false);
      }
    } catch (err) {
      if (isCurrent() && !isAbortError(err)) {
        setPreviewState({ ...identity, error: err instanceof Error ? err.message : '读取文件失败' });
      }
    } finally {
      request.finish();
    }
  }, [previewRequest]);

  // Reset selected upload folder & editing mode when switching projects
  useEffect(() => {
    setSelectedDirPath('');
    setDragOverDirPath(null);
    setIsEditing(false);
    setEditorDirty(false);
    setExternalUpdateDetected(false);
  }, [projectId]);

  useLayoutEffect(() => {
    activePreview.current = { projectId, path: activeFilePath };
    setIsEditing(false);
    setEditorDirty(false);
    setExternalUpdateDetected(false);
    if (projectId && activeFilePath) {
      void loadPreview(projectId, activeFilePath);
    }
    return () => {
      previewRequest.cancel();
      activePreview.current = { projectId: null, path: null };
    };
  }, [projectId, activeFilePath, loadPreview, previewRequest]);

  useLayoutEffect(() => {
    setMdMode(activeFilePath && isMarkdownPath(activeFilePath) && !citationSpan ? 'rendered' : 'source');
  }, [activeFilePath, projectId, citationSpan]);

  useEffect(() => {
    if (!projectId || !activeFilePath || !preview?.truncated || !citationSpan || mdMode !== 'source') return;
    const first = preview.first_line ?? 1;
    const last = preview.last_line ?? splitSourceLines(preview.content).length - 1;
    if (citationSpan.start >= first && citationSpan.end <= last) return;
    const start = Math.max(1, citationSpan.start - 2);
    const end = Math.min(start + 1999, Math.max(citationSpan.end + 2, start + 24));
    if (preview.first_line !== start) {
      void loadPreview(projectId, activeFilePath, false, { start, end });
    }
  }, [projectId, activeFilePath, preview, citationSpan, mdMode, loadPreview]);

  // Real-time refresh of open file preview when backend broadcasts project.files_changed (USR-18)
  const prevRefreshNonceRef = useRef(fileRefreshNonce);
  useEffect(() => {
    if (fileRefreshNonce === prevRefreshNonceRef.current) return;
    prevRefreshNonceRef.current = fileRefreshNonce;
    if (!projectId || !activeFilePath) return;
    if (isEditing && editorDirty) {
      setExternalUpdateDetected(true);
      return;
    }
    void loadPreview(projectId, activeFilePath, isEditing);
  }, [fileRefreshNonce, projectId, activeFilePath, isEditing, editorDirty, loadPreview]);

  // Expand parent directories of activeFilePath automatically
  useEffect(() => {
    if (!activeFilePath) return;
    const parts = activeFilePath.split('/').filter(Boolean);
    if (parts.length <= 1) return;
    setExpandedDirs((prev) => {
      const next = { ...prev };
      let acc = '';
      for (let i = 0; i < parts.length - 1; i += 1) {
        acc = acc ? `${acc}/${parts[i]}` : parts[i]!;
        next[acc] = true;
      }
      return next;
    });
  }, [activeFilePath]);

  // Split resizer mouse drag
  const startSplitResize = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDraggingSplit(true);
    const startX = e.clientX;
    const startW = treeWidth;
    const onMove = (ev: PointerEvent) => {
      const delta = startX - ev.clientX;
      const containerW = splitContainerRef.current?.clientWidth ?? 600;
      const maxW = Math.max(200, Math.min(380, containerW - 180));
      setTreeWidth(Math.max(165, Math.min(maxW, Math.round(startW + delta))));
    };
    const onUp = () => {
      setDraggingSplit(false);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const handleCopyContent = async () => {
    if (!preview?.content) return;
    try {
      await navigator.clipboard.writeText(preview.content);
      setCopiedFile(true);
      setMoreMenuOpen(false);
      showToast('已复制文件内容', 'success');
      setTimeout(() => setCopiedFile(false), 1500);
    } catch {
      showToast('复制失败', 'error');
    }
  };

  const handleCopyPath = async () => {
    if (!activeFilePath) return;
    try {
      await navigator.clipboard.writeText(activeFilePath);
      setMoreMenuOpen(false);
      showToast('已复制文件路径', 'info');
    } catch {
      showToast('复制失败', 'error');
    }
  };

  const expandPathAncestors = useCallback((dirPath: string) => {
    const parts = dirPath.split('/').filter(Boolean);
    if (parts.length === 0) return;
    setExpandedDirs((prev) => {
      const next = { ...prev };
      let acc = '';
      for (const part of parts) {
        acc = acc ? `${acc}/${part}` : part;
        next[acc] = true;
      }
      return next;
    });
  }, []);

  const uploadFilesToDir = useCallback(
    async (files: File[], targetDir: string) => {
      if (!projectId || files.length === 0) return;
      const cleanDir = targetDir.replace(/^\/+|\/+$/g, '');
      let uploadedCount = 0;
      for (const file of files) {
        const relPath = cleanDir ? `${cleanDir}/${file.name}` : file.name;
        try {
          const res = await uploadFile(projectId, file, false, relPath);
          uploadedCount += 1;
          if (cleanDir) {
            expandPathAncestors(cleanDir);
          }
          openFileTab(res.path, undefined, undefined, projectId);
        } catch (err) {
          showToast(err instanceof Error ? err.message : `上传 ${file.name} 失败`, 'error');
        }
      }
      if (uploadedCount > 0) {
        showToast(
          cleanDir
            ? `已上传 ${uploadedCount} 个文件至 ${cleanDir}/`
            : `已上传 ${uploadedCount} 个文件`,
          'success',
        );
      }
    },
    [projectId, uploadFile, expandPathAncestors, openFileTab, showToast],
  );

  const handleCreateSubmit = async () => {
    if (!projectId || !creatingKind) return;
    const cleaned = createDraft.trim().replace(/^\/+/, '');
    if (!cleaned) {
      setCreatingKind(null);
      return;
    }
    const targetPath =
      selectedDirPath && !cleaned.includes('/') ? `${selectedDirPath}/${cleaned}` : cleaned;
    try {
      const created = await createFileOrDir(projectId, targetPath, creatingKind === 'dir', '');
      setCreatingKind(null);
      setCreateDraft('');
      if (selectedDirPath) {
        expandPathAncestors(selectedDirPath);
      }
      if (!created.is_dir) {
        openFileTab(created.path, undefined, undefined, projectId);
      } else {
        setSelectedDirPath(created.path);
        expandPathAncestors(created.path);
      }
      showToast(`已创建 ${created.name}`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '创建失败', 'error');
    }
  };

  const handleRenameSubmit = async (oldPath: string) => {
    if (!projectId) return;
    const trimmed = renameDraft.trim();
    setRenamingPath(null);
    if (!trimmed) return;
    const parent = oldPath.includes('/') ? oldPath.slice(0, oldPath.lastIndexOf('/')) : '';
    const nextPath = trimmed.includes('/') ? trimmed : parent ? `${parent}/${trimmed}` : trimmed;
    if (nextPath === oldPath) return;
    try {
      await renameFileOrDir(projectId, oldPath, nextPath);
      showToast('已重命名', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const handleDeleteNode = async (node: FileTreeNode) => {
    if (!projectId) return;
    const ok = window.confirm(`确定删除「${node.name}」吗？`);
    if (!ok) return;
    try {
      await deleteFile(projectId, node.path);
      showToast(`已删除 ${node.name}`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const handleDropFiles = async (e: React.DragEvent<HTMLElement>, overrideDir?: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOverTree(false);
    setDragOverDirPath(null);
    const files = Array.from(e.dataTransfer.files);
    if (files.length === 0) return;
    await uploadFilesToDir(files, overrideDir !== undefined ? overrideDir : selectedDirPath);
  };

  const breadcrumbSegments = useMemo(() => {
    if (!activeFilePath) return [];
    return activeFilePath.split('/').filter(Boolean);
  }, [activeFilePath]);

  const renderTreeNodes = (nodes: FileTreeNode[], depth = 0) => {
    return nodes.map((node) => {
      const isExpanded = Boolean(expandedDirs[node.path]);
      const isSelectedFile = !node.is_dir && node.path === activeFilePath;
      const isSelectedDir = node.is_dir && node.path === selectedDirPath;
      const isDragTargetDir = node.is_dir && dragOverDirPath === node.path;
      const isSelected = isSelectedFile || isSelectedDir;
      const isRenaming = renamingPath === node.path;

      return (
        <div key={node.path}>
          <div
            data-testid={`file-tree-node-${node.path}`}
            data-selected-dir={isSelectedDir ? 'true' : undefined}
            onDragOver={
              node.is_dir
                ? (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setDragOverDirPath(node.path);
                    setDragOverTree(false);
                  }
                : undefined
            }
            onDragLeave={
              node.is_dir
                ? (e) => {
                    e.stopPropagation();
                    if (dragOverDirPath === node.path) setDragOverDirPath(null);
                  }
                : undefined
            }
            onDrop={
              node.is_dir
                ? (e) => {
                    void handleDropFiles(e, node.path);
                  }
                : undefined
            }
            className="group flex items-center gap-1 rounded-[7px] py-1 pr-1.5 transition-colors"
            style={{
              paddingLeft: `${8 + depth * 14}px`,
              backgroundColor: isDragTargetDir
                ? 'var(--accent-cobalt-soft)'
                : isSelected
                  ? 'var(--bg-active)'
                  : 'transparent',
              boxShadow: isDragTargetDir ? 'inset 0 0 0 1px var(--accent-cobalt-border)' : 'none',
            }}
            onMouseEnter={(e) => {
              if (!isSelected && !isDragTargetDir) {
                e.currentTarget.style.backgroundColor = 'var(--hover-wash)';
              }
            }}
            onMouseLeave={(e) => {
              if (!isSelected && !isDragTargetDir) {
                e.currentTarget.style.backgroundColor = 'transparent';
              }
            }}
          >
            <button
              type="button"
              onClick={() => {
                if (node.is_dir) {
                  setSelectedDirPath(node.path);
                  setExpandedDirs((prev) => ({ ...prev, [node.path]: !prev[node.path] }));
                } else {
                  const parentDir = node.path.includes('/')
                    ? node.path.slice(0, node.path.lastIndexOf('/'))
                    : '';
                  setSelectedDirPath(parentDir);
                  if (node.path !== activeFilePath) previewRequest.cancelTransfer();
                  openFileTab(node.path, undefined, undefined, projectId);
                }
              }}
              title={node.path}
              aria-label={node.path}
              data-path-hint={node.path}
              className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
            >
              <FileTypeIcon name={node.name} isDir={node.is_dir} isOpen={isExpanded} size={15} />
              {isRenaming ? (
                <input
                  type="text"
                  autoFocus
                  value={renameDraft}
                  onChange={(e) => setRenameDraft(e.target.value)}
                  onClick={(e) => e.stopPropagation()}
                  onBlur={() => void handleRenameSubmit(node.path)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleRenameSubmit(node.path);
                    if (e.key === 'Escape') setRenamingPath(null);
                  }}
                  className="min-w-0 flex-1 rounded px-1 py-0.5 text-[12.5px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-surface)',
                    boxShadow: '0 0 0 1.5px var(--accent-cobalt-solid)',
                  }}
                />
              ) : (
                <span
                  className="truncate text-[13px]"
                  style={{
                    color: 'var(--fg-primary)',
                    fontWeight: isSelected ? 500 : 400,
                  }}
                >
                  {node.name}
                </span>
              )}
            </button>

            {!isRenaming && (
              <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    setRenameDraft(node.name);
                    setRenamingPath(node.path);
                  }}
                  title="重命名"
                  className="flex size-6 items-center justify-center rounded hover:bg-[var(--hover-wash-strong)]"
                  style={{ color: 'var(--fg-muted)' }}
                >
                  <Pencil size={11} />
                </button>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    void handleDeleteNode(node);
                  }}
                  title="删除"
                  className="flex size-6 items-center justify-center rounded hover:bg-[var(--hover-wash-strong)]"
                  style={{ color: 'var(--accent-coral-solid)' }}
                >
                  <Trash2 size={11} />
                </button>
              </div>
            )}
          </div>

          {node.is_dir && isExpanded && node.children.length > 0 && (
            <div>{renderTreeNodes(node.children, depth + 1)}</div>
          )}
        </div>
      );
    });
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <input
        ref={fileUploadInputRef}
        data-testid="workspace-file-upload-input"
        type="file"
        multiple
        className="hidden"
        onChange={async (e) => {
          const files = Array.from(e.currentTarget.files ?? []);
          e.currentTarget.value = '';
          await uploadFilesToDir(files, uploadDirectoryRef.current);
        }}
      />
      {/* Secondary Breadcrumb & Single-File Action Bar (Reference Image 3) */}
      <div
        className="rev-workspace-toolbar flex h-[40px] shrink-0 items-center justify-between gap-2 px-4"
        style={{
          backgroundColor: 'var(--bg-surface)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden text-[13px]">
          <span
            className={`max-w-[40%] truncate ${activeFilePath ? 'rev-breadcrumb-ancestor' : ''}`}
            title={projectName}
            style={{ color: 'var(--fg-secondary)' }}
          >
            {projectName}
          </span>
          {breadcrumbSegments.length === 0 ? (
            <>
              <ChevronRight size={13} style={{ color: 'var(--fg-placeholder)' }} />
              <span style={{ color: 'var(--fg-muted)' }}>工作区</span>
            </>
          ) : (
            breadcrumbSegments.map((seg, idx) => {
              const isLast = idx === breadcrumbSegments.length - 1;
              return (
                <span
                  key={`${seg}-${idx}`}
                  className={`flex min-w-0 items-center gap-1.5 ${isLast ? '' : 'rev-breadcrumb-ancestor'}`}
                >
                  <ChevronRight
                    size={13}
                    className="rev-breadcrumb-ancestor shrink-0"
                    style={{ color: 'var(--fg-placeholder)' }}
                  />
                  {isLast ? (
                    <span
                      tabIndex={0}
                      role="note"
                      title={activeFilePath ?? undefined}
                      aria-label={activeFilePath ?? undefined}
                      data-path-hint={activeFilePath}
                      className="flex min-w-0 items-center gap-1.5 rounded font-medium"
                      style={{ color: 'var(--fg-primary)' }}
                    >
                      <FileTypeIcon name={seg} size={14} />
                      <span className="truncate">{seg}</span>
                    </span>
                  ) : (
                    <span
                      tabIndex={0}
                      role="note"
                      title={breadcrumbSegments.slice(0, idx + 1).join('/')}
                      aria-label={breadcrumbSegments.slice(0, idx + 1).join('/')}
                      data-path-hint={breadcrumbSegments.slice(0, idx + 1).join('/')}
                      className="truncate rounded"
                      style={{ color: 'var(--fg-secondary)' }}
                    >
                      {seg}
                    </span>
                  )}
                </span>
              );
            })
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {activeFilePath && preview?.editable && (
            <button
              type="button"
              data-testid="toggle-file-edit-btn"
              onClick={() => {
                if (isEditing && editorDirty) {
                  const ok = window.confirm('当前有未保存修改，确定放弃并切换至只读视图吗？');
                  if (!ok) return;
                }
                setIsEditing((v) => !v);
              }}
              title={isEditing ? '切换至只读视图' : '原位编辑文件'}
              className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2 text-[11.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
              style={{
                backgroundColor: isEditing ? 'var(--accent-cobalt-soft)' : 'transparent',
                color: isEditing ? 'var(--accent-cobalt-solid)' : 'var(--fg-secondary)',
              }}
            >
              <Pencil size={12} />
              <span className="rev-workspace-action-label">{isEditing ? '编辑中' : '编辑'}</span>
            </button>
          )}

          {activeFilePath &&
            preview &&
            preview.preview_kind !== 'pdf' &&
            preview.preview_kind !== 'image' &&
            preview.preview_kind !== 'binary' && (
              <button
                type="button"
                data-testid="toggle-word-wrap-btn"
                onClick={toggleWordWrap}
                title={wordWrap ? '关闭自动换行' : '开启自动换行 (Word Wrap)'}
                className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{
                  backgroundColor: wordWrap ? 'var(--accent-cobalt-soft)' : 'transparent',
                  color: wordWrap ? 'var(--accent-cobalt-solid)' : 'var(--fg-secondary)',
                }}
                aria-label="切换自动换行"
              >
                <WrapText size={14} />
              </button>
            )}

          {activeFilePath && !isEditing && isMarkdownPath(activeFilePath) && (
            <button
              type="button"
              onClick={() => {
                if (mdMode === 'source' && preview?.first_line && projectId) {
                  void loadPreview(projectId, activeFilePath);
                }
                setMdMode(mdMode === 'rendered' ? 'source' : 'rendered');
              }}
              title={mdMode === 'rendered' ? '切换源码' : '切换阅读视图'}
              aria-label={mdMode === 'rendered' ? '切换源码' : '切换阅读视图'}
              className="mr-1 inline-flex h-7 items-center gap-1 rounded-[7px] px-2 text-[11.5px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
            >
              {mdMode === 'rendered' ? <Code2 size={13} /> : <Eye size={13} />}
              <span className="rev-workspace-action-label">{mdMode === 'rendered' ? '源码' : '阅读'}</span>
            </button>
          )}

          {activeFilePath && (
            <div ref={moreRef} className="relative">
              <button
                type="button"
                data-testid="file-more-menu-btn"
                onClick={() => setMoreMenuOpen((v) => !v)}
                title="文件操作"
                className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{ color: 'var(--fg-secondary)' }}
                aria-label="文件更多操作"
              >
                <MoreVertical size={15} />
              </button>

              {moreMenuOpen && (
                <div className="optical-popover absolute right-0 top-8 z-40 w-40 rounded-[12px] p-1 text-[12.5px]">
                  <button
                    type="button"
                    disabled={!preview?.content}
                    onClick={() => void handleCopyContent()}
                    className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)] disabled:opacity-45"
                  >
                    {copiedFile ? (
                      <Check size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
                    ) : (
                      <Copy size={13} />
                    )}
                    <span>复制文件内容</span>
                  </button>
                  {projectId && (
                    <a
                      href={getProjectFileDownloadUrl(projectId, activeFilePath)}
                      download
                      onClick={() => setMoreMenuOpen(false)}
                      className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                    >
                      <Download size={13} />
                      <span>下载文件</span>
                    </a>
                  )}
                  <button
                    type="button"
                    onClick={() => void handleCopyPath()}
                    className="flex w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                  >
                    <Copy size={13} />
                    <span>复制路径</span>
                  </button>
                </div>
              )}
            </div>
          )}

          <button
            type="button"
            onClick={() => {
              if (projectId && activeFilePath) {
                void loadPreview(projectId, activeFilePath);
              } else if (projectId) {
                void fetchFiles(projectId);
              }
            }}
            title="刷新当前文件"
            className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-secondary)' }}
            aria-label="刷新当前文件"
          >
            <RotateCw size={14} className={loadingPreview ? 'animate-rev-spin' : ''} />
          </button>

          <button
            type="button"
            data-testid="toggle-right-filetree-btn"
            onClick={toggleRightFileTree}
            title={rightFileTreeOpen ? '收起文件树' : '展开文件树'}
            className="rev-inspector-tree-toggle flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors"
            style={{
              backgroundColor: rightFileTreeOpen ? 'var(--bg-active)' : 'transparent',
              color: rightFileTreeOpen ? 'var(--fg-primary)' : 'var(--fg-secondary)',
            }}
            aria-label="切换右侧文件树"
          >
            <PanelRight size={15} strokeWidth={1.75} />
          </button>
        </div>
      </div>

      {/* Left Content Viewer + Hairline Splitter + Right Workspace Tree (Reference Image 3) */}
      <div
        ref={splitContainerRef}
        className={`rev-workspace-split flex min-h-0 flex-1 overflow-hidden ${draggingSplit ? 'select-none' : ''}`}
      >
        {/* Left: Virtualized Code / Inline Editor / Dual PDF / Markdown / Image / Table / Binary Reader */}
        <div
          className="flex min-w-0 flex-1 flex-col overflow-hidden"
          style={{ backgroundColor: 'var(--bg-code)' }}
        >
          {projectId && activeFilePath && preview && !isEditing && PROJECT_SKILL_DOCUMENT.test(activeFilePath) && (
            <ProjectSkillReview
              key={`${projectId}/${activeFilePath}`}
              projectId={projectId}
              preview={preview}
              onUpdated={() => void loadPreview(projectId, activeFilePath)}
            />
          )}
          {!activeFilePath ? (
            <div className="flex h-full flex-col items-center justify-center px-6 text-center">
              {emptyWorkspace ? (
                <>
                  <p className="text-[13.5px]" style={{ color: 'var(--fg-secondary)' }}>
                    工作区还没有文件
                  </p>
                  <button
                    type="button"
                    title="上传至根目录"
                    onClick={() => {
                      uploadDirectoryRef.current = '';
                      fileUploadInputRef.current?.click();
                    }}
                    className="mt-3 inline-flex min-h-10 items-center gap-2 rounded-lg
                      border border-[var(--border-card)] bg-[var(--bg-surface)] px-3 text-[13px]
                      font-medium transition-colors hover:bg-[var(--hover-wash-strong)]"
                    style={{ color: 'var(--fg-primary)' }}
                  >
                    <Upload size={14} aria-hidden="true" />
                    上传第一个文件
                  </button>
                </>
              ) : (
                <p className="text-[13.5px]" style={{ color: 'var(--fg-muted)' }}>
                  从右侧工作区选择文件即可阅读内容
                </p>
              )}
            </div>
          ) : loadingPreview ? (
            <div
              className="flex h-full items-center justify-center gap-2 text-[13px]"
              style={{ color: 'var(--fg-muted)' }}
            >
              <Loader2 size={15} className="animate-rev-spin" />
              <span>正在读取文件…</span>
            </div>
          ) : previewError ? (
            <div className="p-5 text-[13px]" style={{ color: 'var(--accent-coral-solid)' }}>
              {previewError}
            </div>
          ) : isEditing && preview && projectId ? (
            <InlineFileEditor
              projectId={projectId}
              preview={preview}
              wordWrap={wordWrap}
              externalUpdateDetected={externalUpdateDetected}
              onSave={updateFileContent}
              onReloadLatest={async (full = true) => {
                await loadPreview(projectId, activeFilePath, full);
              }}
              onSaved={(updated, nextContent) => {
                if (!currentPreview || !previewRequest.isCurrent(currentPreview.requestId)) return;
                setPreviewState((prev) => prev?.requestId === currentPreview.requestId && prev.data
                  ? { ...prev, data: { ...prev.data, content: nextContent, etag: updated.etag,
                      size_bytes: updated.size_bytes, truncated: false } }
                  : prev);
                setExternalUpdateDetected(false);
                showToast('文件已保存', 'success');
              }}
              onExitEdit={() => setIsEditing(false)}
              onDirtyChange={setEditorDirty}
            />
          ) : preview?.preview_kind === 'pdf' && projectId ? (
            <PdfDualViewer
              projectId={projectId}
              preview={preview}
              onRefresh={() => void loadPreview(projectId, activeFilePath)}
            />
          ) : (preview?.preview_kind === 'image' || isImagePath(activeFilePath)) && projectId ? (
            <div className="rev-scroll flex h-full items-center justify-center overflow-auto p-6">
              <img
                src={preview?.inline_url || getProjectFileRawUrl(projectId, activeFilePath)}
                alt={activeFilePath}
                className="max-h-full max-w-full rounded-[10px] object-contain"
                style={{ boxShadow: 'var(--shadow-card)' }}
              />
            </div>
          ) : preview?.preview_kind === 'binary' && projectId ? (
            <div
              data-testid="binary-file-card"
              className="flex h-full flex-col items-center justify-center px-6 text-center"
            >
              <div
                className="flex h-12 w-12 items-center justify-center rounded-[14px]"
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <FileArchive size={22} />
              </div>
              <div className="mt-3 text-[14px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                {activeFilePath.split('/').pop()}
              </div>
              <div className="tabular-nums mt-1 text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                二进制文件 · {(preview.size_bytes / 1024).toFixed(1)} KB（不支持纯文本预览）
              </div>
              <a
                href={getProjectFileDownloadUrl(projectId, activeFilePath)}
                download
                className="mt-4 inline-flex h-9 items-center gap-1.5 rounded-[10px] px-4 text-[13px] font-medium text-white"
                style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
              >
                <Download size={14} />
                <span>下载原文件</span>
              </a>
            </div>
          ) : isHtmlPath(activeFilePath) && preview ? (
            <iframe
              title={activeFilePath}
              sandbox="allow-scripts"
              srcDoc={preview.content}
              className="h-full w-full border-0 bg-white"
            />
          ) : isCsvPath(activeFilePath) && preview ? (
            <div className="rev-scroll h-full overflow-auto p-3">
              {(() => {
                const rows = parseDelimitedRows(
                  preview.content,
                  activeFilePath.endsWith('.tsv') ? '\t' : ',',
                );
                const head = rows[0] ?? [];
                const body = rows.slice(1);
                return (
                  <table className="w-full border-collapse text-[12.5px]">
                    <thead>
                      <tr>
                        {head.map((col, idx) => (
                          <th
                            key={idx}
                            className="sticky top-0 px-3 py-2 text-left font-medium"
                            style={{
                              backgroundColor: 'var(--bg-subtle)',
                              borderBottom: '1px solid var(--border-subtle)',
                            }}
                          >
                            {col}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {body.map((row, rIdx) => (
                        <tr key={rIdx}>
                          {row.map((cell, cIdx) => (
                            <td
                              key={cIdx}
                              className="px-3 py-1.5"
                              style={{ borderBottom: '1px solid var(--border-subtle)' }}
                            >
                              {cell}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                );
              })()}
            </div>
          ) : isMarkdownPath(activeFilePath) && mdMode === 'rendered' && preview ? (
            <div className="rev-scroll h-full overflow-y-auto">
              {preview.truncated && (
                <p className="border-b border-[var(--border-subtle)] px-4 py-2 text-[11.5px] text-[var(--fg-secondary)]">
                  当前仅显示文档前段。可切换源码查看引用行。
                </p>
              )}
              <div className="mx-auto max-w-[720px] px-6 py-5">
                <SafeMarkdown content={preview.content} />
              </div>
            </div>
          ) : preview ? (
            <div className="flex h-full flex-col overflow-hidden">
              {preview.truncated && projectId && (
                <div
                  data-testid="preview-truncated-banner"
                  className="flex shrink-0 items-center justify-between gap-2 px-4 py-1.5 text-[11.5px]"
                  style={{
                    backgroundColor: 'var(--accent-amber-soft)',
                    color: 'var(--accent-amber-solid)',
                    borderBottom: '1px solid var(--border-subtle)',
                  }}
                >
                  <span>{preview.first_line
                    ? `第 ${preview.first_line}–${preview.last_line} 行，共 ${preview.total_lines} 行`
                    : `当前仅显示文件前段预览（${(preview.size_bytes / 1024).toFixed(0)} KB）`}</span>
                  <button
                    type="button"
                    data-testid="preview-load-full-btn"
                    onClick={() => void loadPreview(projectId, activeFilePath, true)}
                    disabled={preview.size_bytes > 2 * 1024 * 1024}
                    className="rounded-[6px] px-2 py-0.5 font-medium underline hover:opacity-85"
                  >
                    加载完整内容
                  </button>
                </div>
              )}
              <div className="min-h-0 flex-1">
                <VirtualizedCodeViewer
                  filePath={activeFilePath}
                  content={preview.content}
                  wordWrap={wordWrap}
                  highlightSpan={citationSpan}
                  firstLine={preview.first_line ?? undefined}
                  totalLines={preview.total_lines ?? undefined}
                />
              </div>
            </div>
          ) : null}
        </div>

        {/* Hairline Draggable Vertical Divider + Right Workspace File Tree */}
        {rightFileTreeOpen && (
          <div
            className="rev-inspector-tree flex min-h-0 shrink-0"
            style={{ '--workspace-tree-width': `${treeWidth}px` } as CSSProperties}
          >
            <div
              onPointerDown={startSplitResize}
              className="rev-inspector-tree-divider w-[4px] shrink-0 cursor-col-resize transition-colors hover:bg-[var(--accent-cobalt-border)]"
              style={{ borderLeft: '1px solid var(--border-subtle)' }}
              title="拖拽调节文件树宽度"
            />

            <aside
              data-testid="workspace-file-tree"
              onDragOver={(e) => {
                e.preventDefault();
                setDragOverTree(true);
              }}
              onDragLeave={() => setDragOverTree(false)}
              onDrop={(e) => void handleDropFiles(e)}
              className="flex h-full shrink-0 flex-col overflow-hidden"
              style={{
                backgroundColor: dragOverTree ? 'var(--accent-cobalt-soft)' : 'var(--bg-surface)',
              }}
            >
              {/* Tree Header ("工作区" + create/upload/refresh) */}
              <div className="flex h-[38px] shrink-0 items-center justify-between px-3">
                <div className="flex items-center gap-1 text-[13px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  <span>工作区</span>
                  <ChevronDown size={13} style={{ color: 'var(--fg-muted)' }} />
                </div>

                <div className="flex items-center gap-0.5">
                  <button
                    type="button"
                    onClick={() => {
                      setCreatingKind('file');
                      setCreateDraft('');
                    }}
                    title={selectedDirPath ? `在 ${selectedDirPath}/ 中新建文件` : '新建文件'}
                    className="flex size-[26px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    <FilePlus2 size={13} />
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setCreatingKind('dir');
                      setCreateDraft('');
                    }}
                    title={selectedDirPath ? `在 ${selectedDirPath}/ 中新建文件夹` : '新建文件夹'}
                    className="flex size-[26px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    <FolderPlus size={13} />
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-upload-btn"
                    onClick={() => {
                      uploadDirectoryRef.current = selectedDirPath;
                      fileUploadInputRef.current?.click();
                    }}
                    title={selectedDirPath ? `上传至 ${selectedDirPath}/` : emptyWorkspace ? '上传文件' : '上传至根目录'}
                    className="flex size-[26px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{ color: selectedDirPath ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)' }}
                  >
                    <Upload size={13} />
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-kb-btn"
                    onClick={() => {
                      const next = !kbPanelOpen;
                      setKbPanelOpen(next);
                      if (next && projectId) {
                        void fetchKbStatus(projectId);
                      }
                    }}
                    title="项目知识库索引状态 (Hybrid RAG)"
                    className="flex size-[26px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor: kbPanelOpen ? 'var(--accent-cobalt-soft)' : 'transparent',
                      color: kbPanelOpen ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
                    }}
                  >
                    <Database size={13} />
                  </button>
                  <button
                    type="button"
                    onClick={() => projectId && void fetchFiles(projectId)}
                    title="刷新文件树"
                    className="flex size-[26px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    <RotateCw size={13} />
                  </button>
                </div>
              </div>

              {/* Project Hybrid RAG KB Compact Status & Sync Drawer (ISS-FB09) */}
              {kbPanelOpen && projectId && (
                <div
                  data-testid="workspace-kb-panel"
                  className="mx-2.5 mb-2 space-y-2 rounded-[10px] p-2.5 text-[11.5px]"
                  style={{
                    backgroundColor: 'var(--bg-rail)',
                    border: '1px solid var(--border-subtle)',
                  }}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-medium" style={{ color: 'var(--fg-primary)' }}>
                      知识库索引
                    </span>
                    <span className="tabular-nums" style={{ color: 'var(--fg-muted)' }}>
                      {kbStatus
                        ? `${kbStatus.docs_count} 文档 · ${kbStatus.chunks_count} 切片 · v${kbStatus.active_generation}`
                        : '读取中…'}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1">
                    <button
                      type="button"
                      data-testid="kb-sync-incremental-btn"
                      disabled={indexingKb}
                      onClick={async () => {
                        try {
                          const res = await indexProjectKb(projectId, 'incremental');
                          showToast(
                            `增量同步完成：${res.docs_indexed} 篇文档，${res.chunks_indexed} 切片`,
                            'success',
                          );
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : '同步失败', 'error');
                        }
                      }}
                      className="h-6 rounded-[6px] px-2 text-[11px] font-medium text-white disabled:opacity-50"
                      style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                    >
                      {indexingKb ? '索引中…' : '增量同步'}
                    </button>
                    <button
                      type="button"
                      data-testid="kb-sync-rebuild-btn"
                      disabled={indexingKb}
                      onClick={async () => {
                        try {
                          const res = await indexProjectKb(projectId, 'rebuild');
                          showToast(
                            `全量重建完成：${res.docs_indexed} 篇文档，${res.chunks_indexed} 切片`,
                            'success',
                          );
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : '重建失败', 'error');
                        }
                      }}
                      className="h-6 rounded-[6px] px-2 text-[11px] transition-colors hover:bg-[var(--hover-wash-strong)] disabled:opacity-50"
                      style={{
                        backgroundColor: 'var(--bg-surface)',
                        color: 'var(--fg-secondary)',
                      }}
                    >
                      全量重建
                    </button>
                    <button
                      type="button"
                      data-testid="kb-clear-btn"
                      disabled={indexingKb}
                      onClick={async () => {
                        const ok = window.confirm('确定清空当前项目的知识库检索索引吗？');
                        if (!ok) return;
                        try {
                          await clearProjectKb(projectId);
                          showToast('已清空项目知识库索引', 'info');
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : '清空失败', 'error');
                        }
                      }}
                      className="h-6 rounded-[6px] px-2 text-[11px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
                      style={{ color: 'var(--accent-coral-solid)' }}
                    >
                      清空索引
                    </button>
                  </div>
                </div>
              )}

              {/* Inline Create File/Folder Bar */}
              {creatingKind && (
                <div className="px-2.5 pb-2">
                  <input
                    type="text"
                    autoFocus
                    value={createDraft}
                    onChange={(e) => setCreateDraft(e.target.value)}
                    placeholder={creatingKind === 'dir' ? '输入文件夹路径，如 src/utils' : '输入文件路径，如 notes.md'}
                    onBlur={() => void handleCreateSubmit()}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void handleCreateSubmit();
                      if (e.key === 'Escape') setCreatingKind(null);
                    }}
                    className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                    style={{
                      backgroundColor: 'var(--bg-subtle)',
                      boxShadow: '0 0 0 1.5px var(--accent-cobalt-solid)',
                    }}
                  />
                </div>
              )}

              {/* Target Folder Hint Pill when a Subdirectory is Selected (USR-10) */}
              {selectedDirPath && (
                <div
                  data-testid="upload-target-dir-pill"
                  className="mx-2.5 mb-1.5 flex items-center justify-between gap-1.5 rounded-[7px] px-2 py-1 text-[11px]"
                  style={{
                    backgroundColor: 'var(--accent-cobalt-soft)',
                    color: 'var(--accent-cobalt-solid)',
                  }}
                >
                  <span className="truncate font-mono">上传至 {selectedDirPath}/</span>
                  <button
                    type="button"
                    onClick={() => setSelectedDirPath('')}
                    title="重置为项目根目录"
                    className="shrink-0 rounded p-0.5 hover:bg-[var(--hover-wash-strong)]"
                  >
                    <X size={11} />
                  </button>
                </div>
              )}

              {/* Real Nested File Tree */}
              <div
                className="rev-scroll min-h-0 flex-1 overflow-y-auto px-1.5 pb-4"
                onClick={(e) => {
                  if (e.target === e.currentTarget) {
                    setSelectedDirPath('');
                  }
                }}
              >
                <button
                  type="button"
                  onClick={() => setSelectedDirPath('')}
                  className="mb-1 flex w-full items-center gap-1.5 rounded-[7px] px-2 py-1 text-left text-[13px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
                  style={{
                    color: 'var(--fg-primary)',
                    backgroundColor: selectedDirPath === '' ? 'var(--bg-subtle)' : 'transparent',
                  }}
                  title="点击选择项目根目录作为上传位置"
                >
                  <FileTypeIcon name={projectName} isDir isOpen size={15} />
                  <span className="truncate">{projectName}</span>
                </button>

                {fileTree.length === 0 ? (
                  <div className="px-3 py-6 text-center text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                    工作区暂无文件，可拖拽上传或点击上方新建
                  </div>
                ) : (
                  <div className="pl-2">{renderTreeNodes(fileTree, 0)}</div>
                )}
              </div>
            </aside>
          </div>
        )}
      </div>
    </div>
  );
}
