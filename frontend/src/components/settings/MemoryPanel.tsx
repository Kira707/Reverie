import { useCallback, useEffect, useRef, useState } from 'react';
import { Brain, Pencil } from 'lucide-react';
import { getMemoryApi, reviewMemoryApi, updateMemoryApi } from '@/api/client';
import { useAuthStore } from '@/stores/authStore';
import { useUiStore } from '@/stores/uiStore';
import type { MemoryEntryOut, MemoryOut, MemoryProposalOut, MemoryReviewAction, MemoryUpdate } from '@/types/api';

const scopeLabel = { user: '个人偏好', project: '当前项目' };
const actionClass = 'min-h-7 shrink-0 rounded-md px-2 py-1 text-[12px] font-medium text-[var(--fg-secondary)] hover:bg-[var(--hover-wash)] active:scale-[.97] motion-safe:transition-transform disabled:opacity-50';

export function useMemory(projectId: string | null, revision: number) {
  const [result, setResult] = useState<{ projectId: string | null; data?: MemoryOut; error?: string }>();
  const activeProject = useRef(projectId);
  activeProject.current = projectId;
  const request = useRef(0);
  const refresh = useCallback(async () => {
    if (activeProject.current !== projectId) return;
    const id = ++request.current;
    try {
      const data = await getMemoryApi(projectId);
      if (id === request.current) setResult({ projectId, data });
    } catch (error) {
      if (id === request.current) setResult({
        projectId, error: error instanceof Error ? error.message : '无法载入记忆',
      });
    }
  }, [projectId]);

  useEffect(() => {
    void refresh();
    return () => { request.current += 1; };
  }, [refresh, revision]);

  const review = async (id: string, action: MemoryReviewAction) => {
    await reviewMemoryApi(id, action);
    await refresh();
  };
  const update = async (id: string, change: MemoryUpdate) => {
    await updateMemoryApi(id, change);
    await refresh();
  };
  const current = result?.projectId === projectId ? result : undefined;
  return { data: current?.data, error: current?.error, refresh, review, update, projectId };
}

type MemoryState = ReturnType<typeof useMemory>;

export function MemoryProposalCard({
  proposal, review, passive = false, onResolved,
}: {
  proposal: MemoryProposalOut;
  review: MemoryState['review'];
  passive?: boolean;
  onResolved?: () => void;
}) {
  const enabled = useAuthStore((s) => s.user?.preferences?.memory_enabled ?? false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const card = useRef<HTMLElement>(null);
  const handleReview = async (action: MemoryReviewAction) => {
    setBusy(true);
    setError('');
    try {
      const restore = card.current?.contains(document.activeElement);
      await review(proposal.id, action);
      if (restore) requestAnimationFrame(() => {
        if (!document.activeElement?.isConnected || document.activeElement === document.body) onResolved?.();
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法处理这条提议');
    } finally {
      setBusy(false);
    }
  };
  return (
    <section ref={card} data-testid={passive ? 'passive-memory-proposal' : 'memory-proposal'}
      aria-label="待确认记忆" className="rounded-[10px] border border-[var(--border-subtle)] bg-[var(--bg-subtle)] px-2.5 py-1.5 text-[12px]">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Brain size={14} aria-hidden="true" className="shrink-0 text-[var(--fg-muted)]" />
        <span className="shrink-0 rounded bg-[var(--bg-surface)] px-1.5 py-0.5 text-[var(--fg-secondary)]">
          {scopeLabel[proposal.scope]}
        </span>
        <span title={passive ? proposal.content : undefined}
          className={`min-w-[7rem] flex-1 text-[var(--fg-primary)] ${passive ? 'truncate' : 'break-words'}`}>
          {proposal.content}
        </span>
        <div className="ml-auto flex gap-1">
          <button type="button" className={`${actionClass} bg-[var(--bg-active)] text-[var(--fg-primary)]`}
            disabled={busy || !enabled} onClick={() => void handleReview('remember')}>记住</button>
          <button type="button" className={actionClass} disabled={busy}
            onClick={() => void handleReview('ignore')}>忽略</button>
        </div>
      </div>
      {!passive && <SourceTime date={proposal.created_at} origin={proposal.origin === 'background' ? '自动发现' : '对话提议'} />}
      {error && <p role="alert" className="mt-1 break-words">{error}</p>}
    </section>
  );
}

function SourceTime({ date, origin }: { date: string; origin: string }) {
  return <p className="text-[11px] text-[var(--fg-muted)]">
    {origin} · <time dateTime={date}>{new Date(date).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })}</time>
  </p>;
}

function MemoryEntryRow({ entry, update }: { entry: MemoryEntryOut; update: MemoryState['update'] }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [forget, setForget] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const textarea = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const forgetButton = useRef<HTMLButtonElement>(null);
  const forgetCancel = useRef<HTMLButtonElement>(null);
  const focusEdit = useRef(false);
  const focusForget = useRef(false);

  useEffect(() => {
    if (draft !== null && focusEdit.current) textarea.current?.focus();
    if (draft === null && focusEdit.current) editButton.current?.focus();
    focusEdit.current = false;
  }, [draft]);

  useEffect(() => {
    if (forget) forgetCancel.current?.focus();
    if (!forget && focusForget.current) forgetButton.current?.focus();
    focusForget.current = false;
  }, [forget]);

  const save = async (change: Omit<MemoryUpdate, 'version'>) => {
    setBusy(true);
    setError('');
    try {
      await update(entry.id, { ...change, version: entry.version });
      if (draft !== null) focusEdit.current = true;
      setDraft(null);
      setForget(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法更新这条记忆');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section data-testid="memory-entry" className="space-y-2 rounded-[10px] border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3">
      {draft === null ? (
        <p className="whitespace-pre-wrap break-words text-[13px] text-[var(--fg-primary)]">{entry.content}</p>
      ) : (
        <form className="space-y-1" onSubmit={(event) => { event.preventDefault(); void save({ content: draft.trim() }); }}>
          <textarea ref={textarea} aria-label="记忆内容" rows={3} value={draft} maxLength={320}
            onChange={(event) => setDraft(event.target.value)}
            className="w-full resize-y rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2 text-[13px]" />
          <div className="flex flex-wrap gap-1">
            <button className={`${actionClass} bg-[var(--bg-active)]`} disabled={busy || !draft.trim()}>保存</button>
            <button type="button" className={actionClass} disabled={busy}
              onClick={() => { focusEdit.current = true; setDraft(null); setError(''); }}>取消编辑</button>
          </div>
        </form>
      )}
      <SourceTime date={entry.created_at} origin={`来源 · v${entry.version} · ${entry.status === 'active' ? '已启用' : '已暂停'}`} />
      {draft === null && !forget && (
        <div className="flex flex-wrap gap-1">
          <button type="button" ref={editButton} className={`${actionClass} inline-flex items-center gap-1`} disabled={busy}
            onClick={() => { focusEdit.current = true; setDraft(entry.content); }}>
            <Pencil size={12} aria-hidden="true" /> 编辑
          </button>
          <button type="button" className={actionClass} disabled={busy}
            onClick={() => void save({ status: entry.status === 'active' ? 'paused' : 'active' })}>
            {entry.status === 'active' ? '暂停' : '恢复'}
          </button>
          <button type="button" ref={forgetButton} className={actionClass} disabled={busy}
            onClick={() => { setForget(true); setError(''); }}>彻底忘掉</button>
        </div>
      )}
      {forget && (
        <div className="space-y-1 text-[12px] text-[var(--fg-secondary)]">
          <p role="status">这条记忆的所有版本将失效，无法恢复。</p>
          <div className="flex flex-wrap gap-1">
            <button type="button" ref={forgetCancel} className={actionClass} disabled={busy}
              onClick={() => { focusForget.current = true; setForget(false); }}>取消</button>
            <button type="button" className={`${actionClass} bg-[var(--accent-coral-soft)]`} disabled={busy}
              onClick={() => void save({ status: 'forgotten' })}>确认彻底忘掉</button>
          </div>
        </div>
      )}
      {error && <p role="alert" className="break-words text-[12px]">{error}</p>}
    </section>
  );
}

export function MemoryPanel({ memory }: { memory: MemoryState }) {
  const [section, setSection] = useState<'user' | 'project' | 'pending'>('user');
  const [saving, setSaving] = useState(false);
  const prefs = useAuthStore((s) => s.user?.preferences);
  const updateSettings = useAuthStore((s) => s.updateSettings);
  const showToast = useUiStore((s) => s.showToast);
  const enabled = prefs?.memory_enabled ?? false;
  const autoSuggest = prefs?.memory_auto_suggest ?? false;
  const toggle = async (key: 'memory_enabled' | 'memory_auto_suggest', value: boolean) => {
    setSaving(true);
    try {
      await updateSettings({ [key]: value });
    } catch (error) {
      showToast(error instanceof Error ? error.message : '设置更新失败，请重试', 'error');
    } finally {
      setSaving(false);
    }
  };
  const entries = memory.data?.entries.filter((entry) => entry.scope === section) ?? [];
  const pending = memory.data?.pending ?? [];

  return (
    <div data-testid="memory-settings" className="space-y-4">
      <div className="space-y-3 rounded-xl border border-[var(--border-subtle)] px-3 py-2">
        <button type="button" role="switch" aria-checked={enabled} disabled={saving}
          onClick={() => void toggle('memory_enabled', !enabled)}
          className="flex min-h-8 w-full items-center justify-between gap-3 rounded-md text-left text-[13px] disabled:opacity-60">
          启用长期记忆系统
          <span className="rev-switch" aria-hidden="true" data-checked={enabled}><span className="rev-switch-thumb" /></span>
        </button>
        <button type="button" role="switch" aria-checked={autoSuggest} disabled={!enabled || saving}
          aria-labelledby="memory-auto-suggest-label" aria-describedby="memory-auto-suggest-description"
          onClick={() => void toggle('memory_auto_suggest', !autoSuggest)}
          className="flex min-h-8 w-full items-center justify-between gap-3 rounded-md text-left text-[13px] text-[var(--fg-secondary)] disabled:opacity-60">
          <span>
            <span id="memory-auto-suggest-label">自动发现待确认候选</span>
            <span id="memory-auto-suggest-description" className="block text-[11.5px] text-[var(--fg-muted)]">候选经你确认后才会生效。</span>
          </span>
          <span className="rev-switch" aria-hidden="true" data-checked={autoSuggest}><span className="rev-switch-thumb" /></span>
        </button>
      </div>
      <nav aria-label="记忆范围" className="flex flex-wrap gap-1">
        {(['user', 'project', 'pending'] as const).map((value) => (
          <button type="button" key={value} aria-current={section === value ? 'page' : undefined}
            className={`${actionClass} ${section === value ? 'bg-[var(--bg-active)] text-[var(--fg-primary)]' : ''}`}
            onClick={() => setSection(value)}>
            {value === 'pending' ? `待确认托盘${pending.length ? ` (${pending.length})` : ''}` : scopeLabel[value]}
          </button>
        ))}
      </nav>
      {memory.error ? (
        <div role="alert" className="space-y-2 break-words text-[13px]">
          <p>{memory.error}</p>
          <button type="button" className={actionClass} onClick={() => void memory.refresh()}>重试</button>
        </div>
      ) : !memory.data ? (
        <p role="status" className="text-[13px] text-[var(--fg-muted)]">正在载入记忆…</p>
      ) : (
        <div className="space-y-2">
          {section === 'pending'
            ? pending.map((proposal) => <MemoryProposalCard key={proposal.id} proposal={proposal} review={memory.review} />)
            : entries.map((entry) => <MemoryEntryRow key={entry.id} entry={entry} update={memory.update} />)}
          {(section === 'pending' ? pending.length : entries.length) === 0 && (
            <p className="text-[13px] text-[var(--fg-muted)]">
              {section === 'pending' ? '没有待确认的提议。'
                : section === 'project' && !memory.projectId ? '打开一个项目即可管理项目记忆。'
                : '还没有保存的记忆。'}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
