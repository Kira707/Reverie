import { useEffect, useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { listProjectSkillsApi, updateProjectSkillApi } from '@/api/client';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { FilePreviewResponse, ProjectSkillOut, ProjectSkillsOut, ProjectSkillStatus } from '@/types/api';

const STATUS_LABEL: Record<ProjectSkillStatus, string> = {
  active: '已激活',
  disabled: '已停用',
};
const actionClass = 'min-h-7 touch-manipulation rounded-[var(--r-sm)] px-2 py-1 text-[var(--fg-primary)] hover:bg-[var(--hover-wash)] active:bg-[var(--hover-wash)] disabled:opacity-50';

function useProjectSkills(projectId: string) {
  const fileRevision = useProjectStore((state) => state.fileRefreshNonceByProject[projectId] ?? 0);
  const [request, setRequest] = useState(0);
  const [data, setData] = useState<ProjectSkillsOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    void listProjectSkillsApi(projectId).then(
      (result) => {
        if (current) {
          setData(result);
          setError(null);
        }
      },
      (err: unknown) => {
        if (current) {
          setData(null);
          setError(err instanceof Error ? err.message : '无法读取项目技能');
        }
      },
    );
    return () => { current = false; };
  }, [projectId, fileRevision, request]);

  const refresh = () => {
    setFailure(null);
    setRequest((n) => n + 1);
  };
  const toggle = async (skill: ProjectSkillOut) => {
    setSaving(skill.name);
    setFailure(null);
    try {
      const updated = await updateProjectSkillApi(projectId, skill, skill.status === 'active' ? 'disabled' : 'active');
      setData((current) => current && {
        ...current,
        skills: current.skills.map((item) => item.name === updated.name ? updated : item),
      });
      refresh();
      return true;
    } catch (err) {
      setFailure(err instanceof Error ? err.message : '技能状态更新失败');
      return false;
    } finally {
      setSaving(null);
    }
  };
  return { data, error, saving, failure, refresh, toggle };
}

export function ProjectSkillsList({ projectId }: { projectId: string }) {
  const { data, error, saving, failure, refresh, toggle } = useProjectSkills(projectId);
  const openFileTab = useUiStore((state) => state.openFileTab);
  return (
    <section aria-label="项目技能" data-testid="project-skills" className="border-b border-[var(--border-subtle)] py-3 text-[12.5px]">
      <h3 className="mb-1 font-medium text-[var(--fg-primary)]">当前项目技能</h3>
      {error ? (
        <p role="alert" className="text-[var(--fg-secondary)]">
          {error} <button type="button" className={actionClass} onClick={refresh}>重试</button>
        </p>
      ) : !data ? (
        <p className="text-[var(--fg-muted)]">正在读取项目技能…</p>
      ) : (
        <>
          {data.skills.length === 0 && (
            <p className="text-[var(--fg-secondary)]">可以让助手把常用流程保存为项目技能，保存后即可使用。</p>
          )}
          {data.skills.map((skill) => (
            <div key={skill.name} className="flex items-start gap-1">
              <button
                type="button"
                className="flex min-w-0 flex-1 items-start gap-2 rounded-[var(--r-sm)] py-2 text-left hover:bg-[var(--hover-wash)]"
                onClick={() => openFileTab(skill.path, undefined, undefined, projectId)}
              >
                <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                  <span className="block font-medium text-[var(--fg-primary)]">{skill.name}</span>
                  <span className="block text-[var(--fg-secondary)]">{skill.description}</span>
                </span>
                <span className="shrink-0 text-[var(--fg-secondary)]">{STATUS_LABEL[skill.status]}</span>
                <ArrowUpRight aria-hidden="true" size={14} className="mt-0.5 shrink-0 text-[var(--fg-secondary)]" />
              </button>
              <button
                type="button"
                className={`${actionClass} mt-1 shrink-0`}
                aria-label={`${skill.status === 'active' ? '停用' : '启用'} ${skill.name}`}
                disabled={saving !== null}
                onClick={() => void toggle(skill)}
              >
                {saving === skill.name ? '更新中…' : skill.status === 'active' ? '停用' : '启用'}
              </button>
            </div>
          ))}
          {failure && <p role="alert">{failure} <button type="button" className={actionClass} onClick={refresh}>重新读取</button></p>}
          {data.diagnostics.map((line) => <p key={line} className="break-words text-[var(--fg-secondary)]">{line}</p>)}
        </>
      )}
    </section>
  );
}

export function ProjectSkillReview({
  projectId, preview, onUpdated,
}: {
  projectId: string;
  preview: FilePreviewResponse;
  onUpdated: () => void;
}) {
  const { data, error, saving, failure, refresh, toggle } = useProjectSkills(projectId);
  const openFileTab = useUiStore((state) => state.openFileTab);
  const skill = data?.skills.find((item) => item.path === preview.path);
  const matchesPreview = skill && !preview.truncated && preview.etag.endsWith(`-${skill.document_sha256}"`);
  const update = async () => {
    if (skill && matchesPreview && await toggle(skill)) {
      onUpdated();
    }
  };
  const reload = () => {
    refresh();
    onUpdated();
  };
  return (
    <section aria-label="项目技能审阅" data-testid="project-skill-review"
      className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-3 py-2 text-[12.5px] text-[var(--fg-secondary)]">
      {skill ? (
        <>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-medium text-[var(--fg-primary)]">{STATUS_LABEL[skill.status]}</span>
            <button type="button" className={actionClass} disabled={saving !== null || !matchesPreview}
              onClick={() => void update()}>{skill.status === 'active' ? '停用技能' : '启用技能'}</button>
          </div>
          {skill.resources.length > 0 && (
            <details className="mt-1">
              <summary className="cursor-pointer">技能资源 ({skill.resources.length})</summary>
              <ul className="rev-scroll max-h-28 overflow-y-auto">
                {skill.resources.map((path) => (
                  <li key={path} className="[overflow-wrap:anywhere]">
                    <button type="button" className={`${actionClass} text-left`}
                      onClick={() => openFileTab(path, undefined, undefined, projectId)}>
                      {path.split('/').slice(3).join('/')}
                    </button>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {!matchesPreview && !saving && !failure && (
            <p>文件与技能目录版本不同。<button type="button" className={actionClass} onClick={reload}>重新读取</button></p>
          )}
        </>
      ) : !error && (
        <p>{data ? '此文件未出现在当前技能目录中。' : '正在检查技能版本…'}</p>
      )}
      {(failure || error) && (
        <p role="alert">{failure || error} <button type="button" className={actionClass} onClick={reload}>重新读取</button></p>
      )}
    </section>
  );
}
