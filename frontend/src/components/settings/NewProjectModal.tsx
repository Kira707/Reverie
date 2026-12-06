import { useState } from 'react';
import { FolderPlus, X } from 'lucide-react';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';

export function NewProjectModal() {
  const { newProjectModalOpen, setNewProjectModalOpen, showToast } = useUiStore();
  const { createProject } = useProjectStore();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!newProjectModalOpen) return null;

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError('请输入项目名称');
      return;
    }
    setSubmitting(true);
    try {
      const project = await createProject({
        name: name.trim(),
        description: description.trim(),
        default_mode: 'standard',
      });
      setName('');
      setDescription('');
      setNewProjectModalOpen(false);
      showToast(`已新建项目「${project.name}」`, 'success');
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建项目失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AccessibleDialog
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[3px]"
      aria-labelledby="new-project-dialog-title"
      onClose={() => setNewProjectModalOpen(false)}
    >
      <div
        className="optical-popover w-full max-w-[420px] rounded-[18px] p-5"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FolderPlus size={17} style={{ color: 'var(--accent-cobalt-solid)' }} />
            <h2 id="new-project-dialog-title" className="text-[15px] font-semibold">新建项目文件夹</h2>
          </div>
          <button
            type="button"
            onClick={() => setNewProjectModalOpen(false)}
            className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="关闭"
          >
            <X size={15} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5">
          <div>
            <label htmlFor="new-project-name" className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
              项目名称
            </label>
            <input
              type="text"
              id="new-project-name"
              data-dialog-focus
              aria-invalid={Boolean(error && !name.trim())}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：产品架构设计"
              className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none transition-shadow focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
              style={{ backgroundColor: 'var(--bg-subtle)' }}
            />
          </div>

          <div>
            <label htmlFor="new-project-description" className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
              简介（可选）
            </label>
            <textarea
              id="new-project-description"
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="简要说明项目内容或目标…"
              className="w-full resize-none rounded-[10px] px-3 py-2 text-[13.5px] outline-none transition-shadow focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
              style={{ backgroundColor: 'var(--bg-subtle)' }}
            />
          </div>

          {error && (
            <div role="alert" className="text-[12.5px]" style={{ color: 'var(--accent-coral-solid)' }}>
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={() => setNewProjectModalOpen(false)}
              className="h-9 rounded-[10px] px-3.5 text-[13px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="h-9 rounded-[10px] px-4 text-[13px] font-medium text-white transition-opacity hover:opacity-95 disabled:opacity-50"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            >
              {submitting ? '创建中…' : '创建'}
            </button>
          </div>
        </form>
      </div>
    </AccessibleDialog>
  );
}
