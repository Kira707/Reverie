import { useState } from 'react';
import { FolderPlus, X } from 'lucide-react';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';

export function NewProjectModal() {
  const { newProjectModalOpen, setNewProjectModalOpen, showToast } = useUiStore();
  const { createProject } = useProjectStore();
  const { createSession, fetchSessions } = useSessionStore();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [seedDemoPaper, setSeedDemoPaper] = useState(true);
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
        seed_demo_paper: seedDemoPaper,
      });
      await fetchSessions(project.id);
      await createSession({ project_id: project.id, title: 'New Session', mode: 'standard' });
      setName('');
      setDescription('');
      setNewProjectModalOpen(false);
      showToast(`已创建工作区「${project.name}」`, 'success');
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建项目失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"
      onClick={() => setNewProjectModalOpen(false)}
    >
      <div
        className="optical-card w-full max-w-[440px] rounded-[14px] p-5"
        style={{ boxShadow: 'var(--shadow-popover)' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FolderPlus size={16} style={{ color: 'var(--accent-cobalt-solid)' }} />
            <h2 className="text-[15px] font-semibold">新建项目工作区</h2>
          </div>
          <button
            type="button"
            onClick={() => setNewProjectModalOpen(false)}
            className="rounded p-1 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            <X size={15} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5">
          <div>
            <label className="mb-1.5 block text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
              项目名称
            </label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：论文精读工作区"
              className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            />
          </div>

          <div>
            <label className="mb-1.5 block text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
              简介（可选）
            </label>
            <textarea
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="描述研究主题或工作区目标…"
              className="w-full resize-none rounded-[6px] px-3 py-2 text-[13px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            />
          </div>

          <label className="flex cursor-pointer items-center gap-2 text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
            <input
              type="checkbox"
              checked={seedDemoPaper}
              onChange={(e) => setSeedDemoPaper(e.target.checked)}
              className="h-3.5 w-3.5 accent-[var(--accent-cobalt-solid)]"
            />
            <span>种入预置论文示例文档（支持立即测试 glob / grep / read 自主检索）</span>
          </label>

          {error && (
            <div className="text-[12px]" style={{ color: 'var(--accent-coral-solid)' }}>
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={() => setNewProjectModalOpen(false)}
              className="h-8 rounded-[6px] px-3 text-[12.5px] hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="h-8 rounded-[6px] px-3.5 text-[12.5px] font-medium text-white disabled:opacity-50"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            >
              {submitting ? '创建中…' : '创建工作区'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
