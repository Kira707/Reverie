import { useEffect, useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { listProjectSkillsApi, updateProjectSkillApi } from '@/api/client';
import { useProjectStore } from '@/stores/projectStore';
import { useUiStore } from '@/stores/uiStore';
import type { FilePreviewResponse, ProjectSkillsOut, ProjectSkillStatus } from '@/types/api';

const STATUS_LABEL: Record<ProjectSkillStatus, string> = {
  experimental: '待审阅',
  active: '已激活',
  disabled: '已停用',
};
const actionClass = 'min-h-7 rounded-[var(--r-sm)] px-2 py-1 text-[var(--fg-primary)] hover:bg-[var(--hover-wash)] disabled:opacity-50';

function useProjectSkills(projectId: string) {
  const fileRevision = useProjectStore((state) => state.fileRefreshNonceByProject[projectId] ?? 0);
  const [request, setRequest] = useState(0);
  const [data, setData] = useState<ProjectSkillsOut | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  return { data, error, refresh: () => setRequest((n) => n + 1) };
}

export function ProjectSkillsList({ projectId }: { projectId: string }) {
  const { data, error, refresh } = useProjectSkills(projectId);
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
            <p className="text-[var(--fg-secondary)]">可以让助手把常用流程保存为项目技能草稿。</p>
          )}
          {data.skills.map((skill) => (
            <button
              type="button"
              key={skill.name}
              className="flex w-full items-start gap-2 rounded-[var(--r-sm)] py-2 text-left hover:bg-[var(--hover-wash)]"
              onClick={() => openFileTab(skill.path, undefined, undefined, projectId)}
            >
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                <span className="block font-medium text-[var(--fg-primary)]">{skill.name}</span>
                <span className="block text-[var(--fg-secondary)]">{skill.description}</span>
              </span>
              <span className="shrink-0 text-[var(--fg-secondary)]">
                {skill.status === 'experimental' ? '审阅草稿' : STATUS_LABEL[skill.status]}
              </span>
              <ArrowUpRight aria-hidden="true" size={14} className="mt-0.5 shrink-0 text-[var(--fg-secondary)]" />
            </button>
          ))}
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
  const { data, error, refresh } = useProjectSkills(projectId);
  const openFileTab = useUiStore((state) => state.openFileTab);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const skill = data?.skills.find((item) => item.path === preview.path);
  const matchesPreview = skill && !preview.truncated && preview.etag.endsWith(`-${skill.document_sha256}"`);
  const update = async (status: ProjectSkillStatus) => {
    if (!skill || !matchesPreview) return;
    setSaving(true);
    setFailure(null);
    try {
      await updateProjectSkillApi(projectId, skill, status);
      refresh();
      onUpdated();
    } catch (err) {
      setFailure(err instanceof Error ? err.message : '技能状态更新失败');
    } finally {
      setSaving(false);
    }
  };
  const reload = () => {
    setFailure(null);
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
            {skill.status === 'active' ? (
              <button type="button" className={actionClass} disabled={saving || !matchesPreview}
                onClick={() => void update('disabled')}>停用技能</button>
            ) : (
              <button type="button" className={actionClass} disabled={saving || !matchesPreview}
                onClick={() => void update('active')}>在当前项目激活</button>
            )}
            {skill.status !== 'experimental' && (
              <button type="button" className={actionClass} disabled={saving || !matchesPreview}
                onClick={() => void update('experimental')}>退回草稿</button>
            )}
          </div>
          {skill.status === 'experimental' && <p className="mt-1">审阅本文件及其资源后，可将此版本加入当前项目的技能目录。</p>}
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
        <p>{data ? '此技能草稿需要修正后才能激活。' : '正在检查技能版本…'}</p>
      )}
      {(failure || error) && (
        <p role="alert">{failure || error} <button type="button" className={actionClass} onClick={reload}>重新读取</button></p>
      )}
    </section>
  );
}
