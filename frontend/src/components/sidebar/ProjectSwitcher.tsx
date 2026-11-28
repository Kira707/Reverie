import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Database, FolderKanban, Plus } from 'lucide-react';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';

interface ProjectSwitcherProps {
  onSelectProject: (projectId: string) => void;
}

export function ProjectSwitcher({ onSelectProject }: ProjectSwitcherProps) {
  const { projects, activeProjectId, filesByProject, indexingKb } = useProjectStore();
  const { setNewProjectModalOpen, setKbModalOpen } = useUiStore();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const activeProject = projects.find((p) => p.id === activeProjectId) ?? null;

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const ragEnabled = Boolean(activeProject?.rag_enabled);
  const fileCount = activeProject
    ? (filesByProject[activeProject.id]?.filter((f) => !f.is_dir).length ?? 0)
    : 0;

  return (
    <div
      ref={containerRef}
      className="relative flex h-[48px] shrink-0 items-center justify-between gap-1.5 px-2.5"
      style={{ borderBottom: '1px solid var(--border-subtle)' }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex min-w-0 flex-1 items-center gap-2 rounded-[6px] px-2 py-1.5 text-left transition-colors hover:bg-[var(--hover-wash)]"
      >
        <FolderKanban size={15} className="shrink-0" style={{ color: 'var(--mode-accent)' }} />
        <span className="truncate text-[13px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
          {activeProject ? activeProject.name : '选择项目工作区'}
        </span>
        <ChevronDown
          size={13}
          className="ml-auto shrink-0 transition-transform"
          style={{
            color: 'var(--fg-muted)',
            transform: open ? 'rotate(180deg)' : 'rotate(0deg)',
          }}
        />
      </button>

      {/* 8px RAG Status Indicator Dot (§4.1 #1) */}
      <span
        data-testid="rag-status-dot"
        data-rag-state={indexingKb ? 'indexing' : ragEnabled ? 'ready' : 'basic'}
        className="flex h-6 w-5 shrink-0 items-center justify-center"
        title={
          indexingKb
            ? '知识库正在增量解析与向量化构建中…'
            : ragEnabled
              ? `Hybrid RAG 知识库索引已就绪 · ${fileCount} 个文件`
              : `基础自主检索模式 (glob + grep + read) · ${fileCount} 个文件`
        }
      >
        <span
          className={`h-2 w-2 rounded-full ${indexingKb ? 'animate-rev-pulse' : ''}`}
          style={
            indexingKb
              ? { backgroundColor: 'var(--accent-cobalt-solid)' }
              : ragEnabled
                ? { backgroundColor: 'var(--accent-emerald-solid)' }
                : {
                    backgroundColor: 'transparent',
                    border: '1.5px solid var(--fg-muted)',
                  }
          }
        />
      </span>

      {/* Knowledge Base & RAG Debugger Modal Trigger */}
      <button
        type="button"
        disabled={!activeProjectId}
        onClick={() => setKbModalOpen(true)}
        data-testid="open-kb-modal-btn"
        title="打开项目知识库与 Hybrid RAG 检索调试台"
        aria-label="打开项目知识库"
        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-40"
        style={{ color: ragEnabled ? 'var(--accent-emerald-solid)' : 'var(--fg-secondary)' }}
      >
        <Database size={14} />
      </button>

      {/* Dropdown Popover */}
      {open && (
        <div className="optical-popover absolute left-2.5 right-2.5 top-[44px] z-40 rounded-[10px] p-1.5">
          <div className="px-2 py-1 text-[11px] font-medium" style={{ color: 'var(--fg-muted)' }}>
            项目工作区 ({projects.length})
          </div>
          <div className="rev-scroll max-h-56 overflow-y-auto py-0.5">
            {projects.length === 0 ? (
              <div className="px-2 py-3 text-center text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
                暂无项目
              </div>
            ) : (
              projects.map((p) => {
                const isSelected = p.id === activeProjectId;
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      onSelectProject(p.id);
                    }}
                    className="flex w-full items-center gap-2 rounded-[6px] px-2 py-1.5 text-left text-[12.5px] transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor: isSelected ? 'var(--bg-tonal-4)' : undefined,
                      color: isSelected ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                    }}
                  >
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={
                        p.rag_enabled
                          ? { backgroundColor: 'var(--accent-emerald-solid)' }
                          : { border: '1.5px solid var(--fg-muted)' }
                      }
                    />
                    <span className="truncate flex-1">{p.name}</span>
                    {isSelected && <Check size={13} style={{ color: 'var(--mode-accent)' }} />}
                  </button>
                );
              })
            )}
          </div>
          <div className="mt-1 pt-1" style={{ borderTop: '1px solid var(--border-subtle)' }}>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setNewProjectModalOpen(true);
              }}
              className="flex w-full items-center gap-2 rounded-[6px] px-2 py-1.5 text-[12.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--accent-cobalt-solid)' }}
            >
              <Plus size={14} />
              <span>新建项目工作区</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
