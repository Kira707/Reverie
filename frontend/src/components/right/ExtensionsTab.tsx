import { useEffect, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Plus,
  RotateCcw,
  RotateCw,
  Trash2,
} from 'lucide-react';
import { formatCompactTokens } from '@/core/eventProjector';
import { useExtensionStore } from '@/stores/extensionStore';
import { useUiStore } from '@/stores/uiStore';
import type {
  InjectionMode,
  LorebookExtensionOut,
  McpExtensionOut,
  PresetExtensionOut,
  SkillExtensionOut,
} from '@/types/api';

type ExtSubTab = 'skills' | 'mcps' | 'presets_lorebooks';

/**
 * Clean Minimal Flat Extensions Manager (Dynamic Right Tab 1):
 * - Sub-tabs: Skills / MCP / 预设与世界书 (borderless)
 * - Top subtle auto-injected token budget hint
 * - Flat readable rows with per-item independent enabled switch & pull/auto toggle + inline edit drawer
 */
export function ExtensionsTab() {
  const {
    skills,
    mcps,
    presets,
    lorebooks,
    tokenEstimate,
    loading,
    fetchOverview,
    createSkill,
    updateSkill,
    deleteSkill,
    createMcp,
    updateMcp,
    deleteMcp,
    createPreset,
    updatePreset,
    deletePreset,
    createLorebook,
    updateLorebook,
    deleteLorebook,
  } = useExtensionStore();
  const { showToast } = useUiStore();

  const [subTab, setSubTab] = useState<ExtSubTab>('skills');
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  // Skill draft (for create or edit)
  const [skillDraft, setSkillDraft] = useState({
    name: '',
    description: '',
    content: '',
    injection_mode: 'pull' as InjectionMode,
    triggers: '',
  });

  // MCP draft
  const [mcpDraft, setMcpDraft] = useState({
    name: '',
    transport: 'sse' as 'sse' | 'stdio',
    url: '',
    command: '',
  });

  // Preset or Lorebook create mode
  const [plCreateKind, setPlCreateKind] = useState<'preset' | 'lorebook'>('preset');
  const [presetDraft, setPresetDraft] = useState({
    name: '',
    kind: 'preset' as 'preset' | 'character',
    description: '',
    system_prompt: '',
  });
  const [loreDraft, setLoreDraft] = useState({
    name: '',
    content: '',
    injection_mode: 'auto' as InjectionMode,
    keywords: '',
    always_inject: false,
  });

  useEffect(() => {
    void fetchOverview();
  }, [fetchOverview]);

  const openSkillEditor = (s: SkillExtensionOut) => {
    if (expandedId === s.id) {
      setExpandedId(null);
      return;
    }
    setCreating(false);
    setExpandedId(s.id);
    setSkillDraft({
      name: s.name,
      description: s.description,
      content: s.content,
      injection_mode: s.injection_mode,
      triggers: s.triggers.join(', '),
    });
  };

  const openMcpEditor = (m: McpExtensionOut) => {
    if (expandedId === m.id) {
      setExpandedId(null);
      return;
    }
    setCreating(false);
    setExpandedId(m.id);
    setMcpDraft({
      name: m.name,
      transport: m.transport === 'stdio' ? 'stdio' : 'sse',
      url: m.url ?? '',
      command: [m.command ?? '', ...(m.args ?? [])].filter(Boolean).join(' '),
    });
  };

  const openPresetEditor = (p: PresetExtensionOut) => {
    if (expandedId === p.id) {
      setExpandedId(null);
      return;
    }
    setCreating(false);
    setExpandedId(p.id);
    setPresetDraft({
      name: p.name,
      kind: p.kind,
      description: p.description,
      system_prompt: p.system_prompt,
    });
  };

  const openLoreEditor = (l: LorebookExtensionOut) => {
    if (expandedId === l.id) {
      setExpandedId(null);
      return;
    }
    setCreating(false);
    setExpandedId(l.id);
    setLoreDraft({
      name: l.name,
      content: l.content,
      injection_mode: l.injection_mode,
      keywords: l.keywords.join(', '),
      always_inject: l.always_inject,
    });
  };

  const startCreate = () => {
    setExpandedId(null);
    setCreating(true);
    setSkillDraft({ name: '', description: '', content: '', injection_mode: 'pull', triggers: '' });
    setMcpDraft({ name: '', transport: 'sse', url: '', command: '' });
    setPresetDraft({ name: '', kind: 'preset', description: '', system_prompt: '' });
    setLoreDraft({ name: '', content: '', injection_mode: 'auto', keywords: '', always_inject: false });
  };

  const handleSaveSkill = async (existing?: SkillExtensionOut) => {
    const triggers = skillDraft.triggers
      .split(/[,，]/)
      .map((t) => t.trim())
      .filter(Boolean);
    if (!skillDraft.name.trim() || !skillDraft.content.trim()) {
      showToast('请填写名称和技能说明内容', 'error');
      return;
    }
    try {
      if (existing) {
        await updateSkill(existing.id, {
          name: skillDraft.name.trim(),
          description: skillDraft.description.trim(),
          content: skillDraft.content,
          injection_mode: skillDraft.injection_mode,
          triggers,
        });
        setExpandedId(null);
        showToast('已保存技能配置', 'success');
      } else {
        await createSkill({
          name: skillDraft.name.trim(),
          description: skillDraft.description.trim(),
          content: skillDraft.content,
          injection_mode: skillDraft.injection_mode,
          triggers,
        });
        setCreating(false);
        showToast('已新增技能', 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存失败', 'error');
    }
  };

  const handleSaveMcp = async (existing?: McpExtensionOut) => {
    if (!mcpDraft.name.trim()) {
      showToast('请填写 MCP 服务名称', 'error');
      return;
    }
    const tokens = mcpDraft.command
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    try {
      if (existing) {
        await updateMcp(
          existing.id,
          mcpDraft.transport === 'stdio'
            ? {
                name: mcpDraft.name.trim(),
                transport: 'stdio',
                command: tokens[0] ?? '',
                args: tokens.slice(1),
              }
            : {
                name: mcpDraft.name.trim(),
                transport: 'sse',
                url: mcpDraft.url.trim(),
              },
        );
        setExpandedId(null);
        showToast('已更新 MCP 服务', 'success');
      } else {
        await createMcp(
          mcpDraft.transport === 'stdio'
            ? {
                name: mcpDraft.name.trim(),
                transport: 'stdio',
                command: tokens[0] ?? '',
                args: tokens.slice(1),
              }
            : {
                name: mcpDraft.name.trim(),
                transport: 'sse',
                url: mcpDraft.url.trim(),
              },
        );
        setCreating(false);
        showToast('已添加 MCP 服务', 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存 MCP 失败', 'error');
    }
  };

  const handleSavePreset = async (existing?: PresetExtensionOut) => {
    if (!presetDraft.name.trim()) {
      showToast('请填写预设名称', 'error');
      return;
    }
    try {
      if (existing) {
        await updatePreset(existing.id, {
          name: presetDraft.name.trim(),
          description: presetDraft.description.trim(),
          system_prompt: presetDraft.system_prompt,
        });
        setExpandedId(null);
        showToast('已保存预设', 'success');
      } else {
        await createPreset({
          name: presetDraft.name.trim(),
          kind: presetDraft.kind,
          description: presetDraft.description.trim(),
          system_prompt: presetDraft.system_prompt,
        });
        setCreating(false);
        showToast('已新增预设', 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存预设失败', 'error');
    }
  };

  const handleSaveLorebook = async (existing?: LorebookExtensionOut) => {
    if (!loreDraft.name.trim() || !loreDraft.content.trim()) {
      showToast('请填写世界书条目名称与内容', 'error');
      return;
    }
    const keywords = loreDraft.keywords
      .split(/[,，]/)
      .map((k) => k.trim())
      .filter(Boolean);
    try {
      if (existing) {
        await updateLorebook(existing.id, {
          name: loreDraft.name.trim(),
          content: loreDraft.content,
          injection_mode: loreDraft.injection_mode,
          keywords,
          always_inject: loreDraft.always_inject,
        });
        setExpandedId(null);
        showToast('已保存世界书条目', 'success');
      } else {
        await createLorebook({
          name: loreDraft.name.trim(),
          content: loreDraft.content,
          injection_mode: loreDraft.injection_mode,
          keywords,
          always_inject: loreDraft.always_inject,
        });
        setCreating(false);
        showToast('已新增世界书条目', 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存世界书失败', 'error');
    }
  };

  const autoTokens = tokenEstimate.total_auto_injected_tokens;

  return (
    <div data-testid="extensions-tab" className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Sub-navigation & Actions (borderless) */}
      <div
        className="flex shrink-0 items-center justify-between gap-2 px-4 py-2.5"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="flex items-center gap-1">
          {(
            [
              { id: 'skills', label: `Skills (${skills.length})` },
              { id: 'mcps', label: `MCP (${mcps.length})` },
              {
                id: 'presets_lorebooks',
                label: `预设与世界书 (${presets.length + lorebooks.length})`,
              },
            ] as const
          ).map((tab) => {
            const active = subTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setSubTab(tab.id);
                  setExpandedId(null);
                  setCreating(false);
                }}
                className="rounded-[8px] px-2.5 py-1.5 text-[12.5px] transition-colors"
                style={{
                  backgroundColor: active ? 'var(--bg-active)' : 'transparent',
                  color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                  fontWeight: active ? 500 : 400,
                }}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => void fetchOverview()}
            title="刷新扩展列表"
            className="flex h-7 w-7 items-center justify-center rounded-[7px] transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            <RotateCw size={13} className={loading ? 'animate-rev-spin' : ''} />
          </button>
          <button
            type="button"
            data-testid="extensions-add-btn"
            onClick={startCreate}
            className="inline-flex h-7 items-center gap-1 rounded-[8px] px-2.5 text-[12px] font-medium transition-colors hover:opacity-95"
            style={{
              backgroundColor: 'var(--accent-cobalt-soft)',
              color: 'var(--accent-cobalt-solid)',
            }}
          >
            <Plus size={13} />
            <span>新增</span>
          </button>
        </div>
      </div>

      {/* Subtle Auto-Injection Token Budget Notice */}
      <div
        className="flex shrink-0 items-center justify-between px-4 py-2 text-[12px]"
        style={{
          backgroundColor: 'var(--bg-rail)',
          color: 'var(--fg-muted)',
        }}
      >
        <span>当前「自动注入」扩展预估占用</span>
        <span className="tabular-nums font-medium" style={{ color: 'var(--fg-secondary)' }}>
          ~{formatCompactTokens(autoTokens)} tokens
        </span>
      </div>

      {/* Scrollable Minimal Flat List */}
      <div className="rev-scroll min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {/* Create Form Drawer */}
        {creating && (
          <div
            className="mb-4 space-y-2.5 rounded-[14px] p-3.5"
            style={{ backgroundColor: 'var(--bg-subtle)' }}
          >
            <div className="flex items-center justify-between text-[13px] font-medium">
              <span>
                {subTab === 'skills'
                  ? '新增技能'
                  : subTab === 'mcps'
                    ? '新增 MCP 服务'
                    : '新增预设或世界书'}
              </span>
              {subTab === 'presets_lorebooks' && (
                <div className="flex items-center gap-1 text-[12px]">
                  <button
                    type="button"
                    onClick={() => setPlCreateKind('preset')}
                    className="rounded-[7px] px-2 py-0.5"
                    style={{
                      backgroundColor:
                        plCreateKind === 'preset' ? 'var(--bg-surface)' : 'transparent',
                      color:
                        plCreateKind === 'preset' ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    }}
                  >
                    预设/角色
                  </button>
                  <button
                    type="button"
                    onClick={() => setPlCreateKind('lorebook')}
                    className="rounded-[7px] px-2 py-0.5"
                    style={{
                      backgroundColor:
                        plCreateKind === 'lorebook' ? 'var(--bg-surface)' : 'transparent',
                      color:
                        plCreateKind === 'lorebook' ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    }}
                  >
                    世界书
                  </button>
                </div>
              )}
            </div>

            {subTab === 'skills' && (
              <>
                <input
                  type="text"
                  placeholder="技能名称，如 api-security-review"
                  value={skillDraft.name}
                  onChange={(e) => setSkillDraft((s) => ({ ...s, name: e.target.value }))}
                  className="h-9 w-full rounded-[9px] px-3 text-[13px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <input
                  type="text"
                  placeholder="简明说明"
                  value={skillDraft.description}
                  onChange={(e) => setSkillDraft((s) => ({ ...s, description: e.target.value }))}
                  className="h-9 w-full rounded-[9px] px-3 text-[13px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    placeholder="触发关键词（逗号分隔，可选）"
                    value={skillDraft.triggers}
                    onChange={(e) => setSkillDraft((s) => ({ ...s, triggers: e.target.value }))}
                    className="h-9 flex-1 rounded-[9px] px-3 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                  <select
                    value={skillDraft.injection_mode}
                    onChange={(e) =>
                      setSkillDraft((s) => ({
                        ...s,
                        injection_mode: e.target.value as InjectionMode,
                      }))
                    }
                    className="h-9 rounded-[9px] px-2.5 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  >
                    <option value="pull">按需调用</option>
                    <option value="auto">自动注入</option>
                  </select>
                </div>
                <textarea
                  rows={4}
                  placeholder="技能提示词与执行规范（Markdown）"
                  value={skillDraft.content}
                  onChange={(e) => setSkillDraft((s) => ({ ...s, content: e.target.value }))}
                  className="w-full resize-y rounded-[9px] p-3 text-[12.5px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setCreating(false)}
                    className="h-8 rounded-[8px] px-3 text-[12.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-secondary)' }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSaveSkill()}
                    className="h-8 rounded-[8px] px-3.5 text-[12.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                  >
                    保存技能
                  </button>
                </div>
              </>
            )}

            {subTab === 'mcps' && (
              <>
                <div className="flex gap-2">
                  <input
                    type="text"
                    placeholder="服务名称"
                    value={mcpDraft.name}
                    onChange={(e) => setMcpDraft((m) => ({ ...m, name: e.target.value }))}
                    className="h-9 flex-1 rounded-[9px] px-3 text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                  <select
                    value={mcpDraft.transport}
                    onChange={(e) =>
                      setMcpDraft((m) => ({ ...m, transport: e.target.value as 'sse' | 'stdio' }))
                    }
                    className="h-9 rounded-[9px] px-2.5 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  >
                    <option value="sse">SSE</option>
                    <option value="stdio">Stdio</option>
                  </select>
                </div>
                {mcpDraft.transport === 'sse' ? (
                  <input
                    type="text"
                    placeholder="服务地址（如 https://mcp.example.com/sse）"
                    value={mcpDraft.url}
                    onChange={(e) => setMcpDraft((m) => ({ ...m, url: e.target.value }))}
                    className="h-9 w-full rounded-[9px] px-3 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                ) : (
                  <input
                    type="text"
                    placeholder="启动命令（如 npx -y @modelcontextprotocol/server-github）"
                    value={mcpDraft.command}
                    onChange={(e) => setMcpDraft((m) => ({ ...m, command: e.target.value }))}
                    className="h-9 w-full rounded-[9px] px-3 font-mono text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                )}
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setCreating(false)}
                    className="h-8 rounded-[8px] px-3 text-[12.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-secondary)' }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSaveMcp()}
                    className="h-8 rounded-[8px] px-3.5 text-[12.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                  >
                    保存
                  </button>
                </div>
              </>
            )}

            {subTab === 'presets_lorebooks' && plCreateKind === 'preset' && (
              <>
                <div className="flex gap-2">
                  <input
                    type="text"
                    placeholder="预设名称"
                    value={presetDraft.name}
                    onChange={(e) => setPresetDraft((p) => ({ ...p, name: e.target.value }))}
                    className="h-9 flex-1 rounded-[9px] px-3 text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                  <select
                    value={presetDraft.kind}
                    onChange={(e) =>
                      setPresetDraft((p) => ({
                        ...p,
                        kind: e.target.value as 'preset' | 'character',
                      }))
                    }
                    className="h-9 rounded-[9px] px-2.5 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  >
                    <option value="preset">预设</option>
                    <option value="character">角色卡</option>
                  </select>
                </div>
                <input
                  type="text"
                  placeholder="简短描述"
                  value={presetDraft.description}
                  onChange={(e) => setPresetDraft((p) => ({ ...p, description: e.target.value }))}
                  className="h-9 w-full rounded-[9px] px-3 text-[12.5px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <textarea
                  rows={3}
                  placeholder="系统设定提示词"
                  value={presetDraft.system_prompt}
                  onChange={(e) => setPresetDraft((p) => ({ ...p, system_prompt: e.target.value }))}
                  className="w-full resize-y rounded-[9px] p-3 text-[12.5px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setCreating(false)}
                    className="h-8 rounded-[8px] px-3 text-[12.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-secondary)' }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSavePreset()}
                    className="h-8 rounded-[8px] px-3.5 text-[12.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                  >
                    保存
                  </button>
                </div>
              </>
            )}

            {subTab === 'presets_lorebooks' && plCreateKind === 'lorebook' && (
              <>
                <input
                  type="text"
                  placeholder="世界书条目名称"
                  value={loreDraft.name}
                  onChange={(e) => setLoreDraft((l) => ({ ...l, name: e.target.value }))}
                  className="h-9 w-full rounded-[9px] px-3 text-[13px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    placeholder="触发关键词（逗号分隔）"
                    value={loreDraft.keywords}
                    onChange={(e) => setLoreDraft((l) => ({ ...l, keywords: e.target.value }))}
                    className="h-9 flex-1 rounded-[9px] px-3 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  />
                  <select
                    value={loreDraft.injection_mode}
                    onChange={(e) =>
                      setLoreDraft((l) => ({
                        ...l,
                        injection_mode: e.target.value as InjectionMode,
                      }))
                    }
                    className="h-9 rounded-[9px] px-2.5 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)' }}
                  >
                    <option value="auto">自动注入</option>
                    <option value="pull">按需调用</option>
                  </select>
                </div>
                <textarea
                  rows={3}
                  placeholder="条目设定内容"
                  value={loreDraft.content}
                  onChange={(e) => setLoreDraft((l) => ({ ...l, content: e.target.value }))}
                  className="w-full resize-y rounded-[9px] p-3 text-[12.5px] outline-none"
                  style={{ backgroundColor: 'var(--bg-surface)' }}
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setCreating(false)}
                    className="h-8 rounded-[8px] px-3 text-[12.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-secondary)' }}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSaveLorebook()}
                    className="h-8 rounded-[8px] px-3.5 text-[12.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                  >
                    保存
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {/* SKILLS FLAT LIST */}
        {subTab === 'skills' && (
          <div className="divide-y" style={{ borderColor: 'var(--border-subtle)' }}>
            {skills.map((skill) => {
              const isOpen = expandedId === skill.id;
              return (
                <div key={skill.id} className="py-3">
                  <div className="flex items-start justify-between gap-3">
                    <button
                      type="button"
                      onClick={() => openSkillEditor(skill)}
                      className="flex min-w-0 flex-1 items-start gap-2 text-left"
                    >
                      <span className="mt-0.5 shrink-0" style={{ color: 'var(--fg-muted)' }}>
                        {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span
                            className="truncate text-[13.5px] font-medium"
                            style={{ color: 'var(--fg-primary)' }}
                          >
                            {skill.name}
                          </span>
                          {skill.is_builtin && (
                            <span
                              className="rounded-full px-1.5 py-0.5 text-[10.5px]"
                              style={{
                                backgroundColor: 'var(--bg-subtle)',
                                color: 'var(--fg-muted)',
                              }}
                            >
                              内置
                            </span>
                          )}
                        </div>
                        <p
                          className="mt-0.5 line-clamp-2 text-[12.5px] leading-[1.5]"
                          style={{ color: 'var(--fg-muted)' }}
                        >
                          {skill.description || '无说明'}
                        </p>
                      </div>
                    </button>

                    {/* Independent Injection Mode + Toggle Switch */}
                    <div className="flex shrink-0 items-center gap-2 pt-0.5">
                      <button
                        type="button"
                        onClick={() =>
                          void updateSkill(skill.id, {
                            injection_mode: skill.injection_mode === 'auto' ? 'pull' : 'auto',
                          })
                        }
                        title="切换该技能的注入方式"
                        className="rounded-full px-2.5 py-1 text-[11.5px] font-medium transition-colors"
                        style={{
                          backgroundColor:
                            skill.injection_mode === 'auto'
                              ? 'var(--accent-cobalt-soft)'
                              : 'var(--bg-subtle)',
                          color:
                            skill.injection_mode === 'auto'
                              ? 'var(--accent-cobalt-solid)'
                              : 'var(--fg-secondary)',
                        }}
                      >
                        {skill.injection_mode === 'auto' ? '自动' : '按需'}
                      </button>

                      <button
                        type="button"
                        role="switch"
                        aria-checked={skill.enabled}
                        data-checked={skill.enabled ? 'true' : 'false'}
                        onClick={() =>
                          void updateSkill(skill.id, { enabled: !skill.enabled })
                        }
                        className="rev-switch"
                        aria-label={`启用或禁用 ${skill.name}`}
                      >
                        <span className="rev-switch-thumb" />
                      </button>
                    </div>
                  </div>

                  {isOpen && (
                    <div
                      className="mt-3 space-y-2.5 rounded-[12px] p-3"
                      style={{ backgroundColor: 'var(--bg-subtle)' }}
                    >
                      <input
                        type="text"
                        value={skillDraft.description}
                        onChange={(e) =>
                          setSkillDraft((s) => ({ ...s, description: e.target.value }))
                        }
                        placeholder="简明说明"
                        className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                        style={{ backgroundColor: 'var(--bg-surface)' }}
                      />
                      <input
                        type="text"
                        value={skillDraft.triggers}
                        onChange={(e) =>
                          setSkillDraft((s) => ({ ...s, triggers: e.target.value }))
                        }
                        placeholder="触发词（逗号分隔）"
                        className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                        style={{ backgroundColor: 'var(--bg-surface)' }}
                      />
                      <textarea
                        rows={5}
                        value={skillDraft.content}
                        onChange={(e) =>
                          setSkillDraft((s) => ({ ...s, content: e.target.value }))
                        }
                        className="rev-scroll font-mono-code w-full resize-y rounded-[8px] p-2.5 text-[12px] outline-none"
                        style={{ backgroundColor: 'var(--bg-surface)' }}
                      />
                      <div className="flex items-center justify-between pt-1">
                        <button
                          type="button"
                          onClick={() => void deleteSkill(skill.id)}
                          className="inline-flex items-center gap-1 rounded-[7px] px-2 py-1 text-[12px] hover:bg-[var(--hover-wash)]"
                          style={{ color: 'var(--accent-coral-solid)' }}
                        >
                          {skill.is_builtin ? <RotateCcw size={12} /> : <Trash2 size={12} />}
                          <span>{skill.is_builtin ? '恢复默认' : '删除'}</span>
                        </button>
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => setExpandedId(null)}
                            className="h-7 rounded-[7px] px-2.5 text-[12px] hover:bg-[var(--hover-wash)]"
                            style={{ color: 'var(--fg-secondary)' }}
                          >
                            收起
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleSaveSkill(skill)}
                            className="h-7 rounded-[7px] px-3 text-[12px] font-medium text-white"
                            style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                          >
                            保存修改
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* MCP FLAT LIST */}
        {subTab === 'mcps' && (
          <div className="divide-y" style={{ borderColor: 'var(--border-subtle)' }}>
            {mcps.length === 0 ? (
              <div className="py-10 text-center text-[13px]" style={{ color: 'var(--fg-muted)' }}>
                暂未配置 MCP 服务，点击右上角「新增」即可接入外部工具
              </div>
            ) : (
              mcps.map((m) => {
                const isOpen = expandedId === m.id;
                return (
                  <div key={m.id} className="py-3">
                    <div className="flex items-center justify-between gap-3">
                      <button
                        type="button"
                        onClick={() => openMcpEditor(m)}
                        className="flex min-w-0 flex-1 items-start gap-2 text-left"
                      >
                        <span className="mt-0.5 shrink-0" style={{ color: 'var(--fg-muted)' }}>
                          {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                        </span>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 text-[13.5px] font-medium">
                            <span className="truncate">{m.name}</span>
                            <span
                              className="rounded-full px-1.5 py-0.5 font-mono text-[10.5px] uppercase"
                              style={{
                                backgroundColor: 'var(--bg-subtle)',
                                color: 'var(--fg-muted)',
                              }}
                            >
                              {m.transport}
                            </span>
                          </div>
                          <div
                            className="mt-0.5 truncate font-mono text-[12px]"
                            style={{ color: 'var(--fg-muted)' }}
                          >
                            {m.url || [m.command, ...(m.args ?? [])].filter(Boolean).join(' ') || '未填写端点'}
                          </div>
                        </div>
                      </button>

                      <button
                        type="button"
                        role="switch"
                        aria-checked={m.enabled}
                        data-checked={m.enabled ? 'true' : 'false'}
                        onClick={() => void updateMcp(m.id, { enabled: !m.enabled })}
                        className="rev-switch"
                      >
                        <span className="rev-switch-thumb" />
                      </button>
                    </div>

                    {isOpen && (
                      <div
                        className="mt-3 space-y-2 rounded-[12px] p-3"
                        style={{ backgroundColor: 'var(--bg-subtle)' }}
                      >
                        <input
                          type="text"
                          value={mcpDraft.name}
                          onChange={(e) => setMcpDraft((d) => ({ ...d, name: e.target.value }))}
                          className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                          style={{ backgroundColor: 'var(--bg-surface)' }}
                        />
                        {mcpDraft.transport === 'sse' ? (
                          <input
                            type="text"
                            value={mcpDraft.url}
                            onChange={(e) => setMcpDraft((d) => ({ ...d, url: e.target.value }))}
                            className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                            style={{ backgroundColor: 'var(--bg-surface)' }}
                          />
                        ) : (
                          <input
                            type="text"
                            value={mcpDraft.command}
                            onChange={(e) => setMcpDraft((d) => ({ ...d, command: e.target.value }))}
                            className="h-8 w-full rounded-[8px] px-2.5 font-mono text-[12px] outline-none"
                            style={{ backgroundColor: 'var(--bg-surface)' }}
                          />
                        )}
                        <div className="flex justify-between pt-1">
                          <button
                            type="button"
                            onClick={() => void deleteMcp(m.id)}
                            className="inline-flex items-center gap-1 rounded-[7px] px-2 py-1 text-[12px] hover:bg-[var(--hover-wash)]"
                            style={{ color: 'var(--accent-coral-solid)' }}
                          >
                            <Trash2 size={12} />
                            <span>删除</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleSaveMcp(m)}
                            className="h-7 rounded-[7px] px-3 text-[12px] font-medium text-white"
                            style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                          >
                            保存
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* PRESETS & LOREBOOKS FLAT LIST */}
        {subTab === 'presets_lorebooks' && (
          <div className="space-y-5">
            <div>
              <div className="mb-1.5 text-[12px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                预设与角色设定
              </div>
              {presets.length === 0 ? (
                <div className="py-4 text-[12.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                  暂无自定义预设
                </div>
              ) : (
                <div className="divide-y" style={{ borderColor: 'var(--border-subtle)' }}>
                  {presets.map((p) => {
                    const isOpen = expandedId === p.id;
                    return (
                      <div key={p.id} className="py-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => openPresetEditor(p)}
                            className="flex min-w-0 flex-1 items-start gap-2 text-left"
                          >
                            <span className="mt-0.5 shrink-0" style={{ color: 'var(--fg-muted)' }}>
                              {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            </span>
                            <div className="min-w-0">
                              <div className="truncate text-[13.5px] font-medium">{p.name}</div>
                              <div className="truncate text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                                {p.description || p.system_prompt.slice(0, 60) || '无说明'}
                              </div>
                            </div>
                          </button>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={p.enabled}
                            data-checked={p.enabled ? 'true' : 'false'}
                            onClick={() => void updatePreset(p.id, { enabled: !p.enabled })}
                            className="rev-switch"
                          >
                            <span className="rev-switch-thumb" />
                          </button>
                        </div>

                        {isOpen && (
                          <div
                            className="mt-2.5 space-y-2 rounded-[12px] p-3"
                            style={{ backgroundColor: 'var(--bg-subtle)' }}
                          >
                            <input
                              type="text"
                              value={presetDraft.name}
                              onChange={(e) =>
                                setPresetDraft((d) => ({ ...d, name: e.target.value }))
                              }
                              className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                              style={{ backgroundColor: 'var(--bg-surface)' }}
                            />
                            <textarea
                              rows={4}
                              value={presetDraft.system_prompt}
                              onChange={(e) =>
                                setPresetDraft((d) => ({ ...d, system_prompt: e.target.value }))
                              }
                              className="w-full resize-y rounded-[8px] p-2.5 text-[12px] outline-none"
                              style={{ backgroundColor: 'var(--bg-surface)' }}
                            />
                            <div className="flex justify-between">
                              <button
                                type="button"
                                onClick={() => void deletePreset(p.id)}
                                className="inline-flex items-center gap-1 text-[12px]"
                                style={{ color: 'var(--accent-coral-solid)' }}
                              >
                                <Trash2 size={12} />
                                <span>删除</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => void handleSavePreset(p)}
                                className="h-7 rounded-[7px] px-3 text-[12px] font-medium text-white"
                                style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                              >
                                保存
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div>
              <div className="mb-1.5 text-[12px] font-medium" style={{ color: 'var(--fg-muted)' }}>
                世界书知识条目
              </div>
              {lorebooks.length === 0 ? (
                <div className="py-4 text-[12.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                  暂无世界书条目
                </div>
              ) : (
                <div className="divide-y" style={{ borderColor: 'var(--border-subtle)' }}>
                  {lorebooks.map((l) => {
                    const isOpen = expandedId === l.id;
                    return (
                      <div key={l.id} className="py-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => openLoreEditor(l)}
                            className="flex min-w-0 flex-1 items-start gap-2 text-left"
                          >
                            <span className="mt-0.5 shrink-0" style={{ color: 'var(--fg-muted)' }}>
                              {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            </span>
                            <div className="min-w-0">
                              <div className="truncate text-[13.5px] font-medium">{l.name}</div>
                              <div className="truncate text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                                {l.content.slice(0, 72)}
                              </div>
                            </div>
                          </button>

                          <div className="flex shrink-0 items-center gap-2">
                            <button
                              type="button"
                              onClick={() =>
                                void updateLorebook(l.id, {
                                  injection_mode: l.injection_mode === 'auto' ? 'pull' : 'auto',
                                })
                              }
                              className="rounded-full px-2.5 py-1 text-[11.5px] font-medium"
                              style={{
                                backgroundColor:
                                  l.injection_mode === 'auto'
                                    ? 'var(--accent-cobalt-soft)'
                                    : 'var(--bg-subtle)',
                                color:
                                  l.injection_mode === 'auto'
                                    ? 'var(--accent-cobalt-solid)'
                                    : 'var(--fg-secondary)',
                              }}
                            >
                              {l.injection_mode === 'auto' ? '自动' : '按需'}
                            </button>
                            <button
                              type="button"
                              role="switch"
                              aria-checked={l.enabled}
                              data-checked={l.enabled ? 'true' : 'false'}
                              onClick={() => void updateLorebook(l.id, { enabled: !l.enabled })}
                              className="rev-switch"
                            >
                              <span className="rev-switch-thumb" />
                            </button>
                          </div>
                        </div>

                        {isOpen && (
                          <div
                            className="mt-2.5 space-y-2 rounded-[12px] p-3"
                            style={{ backgroundColor: 'var(--bg-subtle)' }}
                          >
                            <input
                              type="text"
                              value={loreDraft.keywords}
                              onChange={(e) =>
                                setLoreDraft((d) => ({ ...d, keywords: e.target.value }))
                              }
                              placeholder="关键词（逗号分隔）"
                              className="h-8 w-full rounded-[8px] px-2.5 text-[12.5px] outline-none"
                              style={{ backgroundColor: 'var(--bg-surface)' }}
                            />
                            <textarea
                              rows={4}
                              value={loreDraft.content}
                              onChange={(e) =>
                                setLoreDraft((d) => ({ ...d, content: e.target.value }))
                              }
                              className="w-full resize-y rounded-[8px] p-2.5 text-[12px] outline-none"
                              style={{ backgroundColor: 'var(--bg-surface)' }}
                            />
                            <div className="flex justify-between">
                              <button
                                type="button"
                                onClick={() => void deleteLorebook(l.id)}
                                className="inline-flex items-center gap-1 text-[12px]"
                                style={{ color: 'var(--accent-coral-solid)' }}
                              >
                                <Trash2 size={12} />
                                <span>删除</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => void handleSaveLorebook(l)}
                                className="h-7 rounded-[7px] px-3 text-[12px] font-medium text-white"
                                style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                              >
                                保存
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
