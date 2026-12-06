import { useCallback, useEffect, useRef, useState } from 'react';
import { FileText, ShieldCheck, ShieldQuestion } from 'lucide-react';
import { getWorkspaceInstructionApi, updateWorkspaceInstructionApi } from '@/api/client';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { WorkspaceInstructionOut } from '@/types/api';

const actionClass = 'min-h-7 shrink-0 rounded-md px-2 text-[12px] font-medium text-[var(--fg-secondary)] hover:bg-[var(--hover-wash)] active:scale-[.97] motion-safe:transition-transform disabled:opacity-50';

export function WorkspaceInstructionCapsule({ projectId, onChanged }: { projectId: string; onChanged: () => void }) {
  const [state, setState] = useState<WorkspaceInstructionOut>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(0);
  const filesRevision = useProjectStore((s) => s.filesRevisionByProject[projectId]);
  const openFile = useUiStore((s) => s.openFileTab);
  const refresh = useCallback(async () => {
    const id = ++request.current;
    try {
      const data = await getWorkspaceInstructionApi(projectId);
      if (id === request.current) { setState(data); setError(''); }
    } catch (err) {
      if (id === request.current) setError(err instanceof Error ? err.message : '无法读取工作区规范状态');
    }
  }, [projectId]);

  useEffect(() => {
    void refresh();
    window.addEventListener('focus', refresh);
    return () => { request.current += 1; window.removeEventListener('focus', refresh); };
  }, [filesRevision, refresh]);

  const review = async (action: 'enable' | 'disable') => {
    if (!state?.rel_path || !state.content_hash) return;
    setBusy(true);
    setError('');
    const id = ++request.current;
    try {
      const data = await updateWorkspaceInstructionApi(projectId, {
        action, rel_path: state.rel_path, content_hash: state.content_hash,
      });
      if (id === request.current) {
        setState(data);
        onChanged();
      }
    } catch (err) {
      await refresh();
      setError(err instanceof Error ? err.message : '无法更新工作区规范授权');
    } finally {
      setBusy(false);
    }
  };

  if ((!state || state.state === 'absent' || !state.rel_path) && !error) return null;

  const applied = state?.state === 'applied';
  const unavailable = state?.state === 'unavailable';
  const pending = state?.state === 'pending';
  const path = state?.rel_path;
  const Icon = applied ? ShieldCheck : pending ? ShieldQuestion : FileText;
  const title = applied ? '已应用工作区规范' : pending ? '待信任规范文件'
    : unavailable ? '工作区规范无法读取' : '工作区规范已停用';

  return (
    <aside data-testid="workspace-instruction-capsule" aria-label="工作区规范"
      className="shrink-0 px-3 pb-1.5 sm:px-5">
      {path && (
        <div className="inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 rounded-[10px] border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2 py-0.5">
          <div className="flex min-h-7 flex-wrap items-center gap-x-1.5 text-[12px] text-[var(--fg-secondary)]" role="status">
            <Icon size={14} aria-hidden="true" className={applied ? 'text-[var(--accent-emerald-solid)]' : 'text-[var(--fg-muted)]'} />
            <span>{title}</span>
            <span className="font-mono text-[11px] text-[var(--fg-primary)]">{path}</span>
          </div>
          {!unavailable && (
            <div className="flex shrink-0 gap-0.5">
              <button type="button" className={actionClass} aria-label={`查看 ${path}`}
                onClick={() => openFile(path, undefined, undefined, projectId)}>查看</button>
              <button type="button" className={`${actionClass} ${pending ? 'bg-[var(--bg-active)]' : ''}`}
                disabled={busy} onClick={() => void review(applied ? 'disable' : 'enable')}>
                {applied ? '停用' : pending ? '信任并启用' : '重新启用'}
              </button>
            </div>
          )}
        </div>
      )}
      {error && <div role="alert" className="flex flex-wrap items-center gap-1 text-[12px] text-[var(--fg-secondary)]">
        <span>{error}</span><button type="button" className={actionClass} onClick={() => void refresh()}>重试</button>
      </div>}
    </aside>
  );
}
