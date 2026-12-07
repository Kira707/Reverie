import { useEffect, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Loader2,
  Plug,
  Plus,
  RotateCcw,
  RotateCw,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { testMcpExtensionApi } from '@/api/client';
import { formatCompactTokens } from '@/core/eventProjector';
import { useExtensionStore } from '@/stores/extensionStore';
import { useUiStore } from '@/stores/uiStore';
import { ProjectSkillsList } from './ProjectSkills';
import {
  MCP_SECRET_MASK,
  type InjectionMode,
  type LorebookExtensionOut,
  type McpConnectionTestOut,
  type McpExtensionCreate,
  type McpExtensionOut,
  type McpExtensionUpdate,
  type McpTransport,
  type PresetExtensionOut,
  type SkillExtensionOut,
} from '@/types/api';

type ExtSubTab = 'skills' | 'mcps' | 'presets_lorebooks';

interface McpKvRow {
  key: string;
  value: string;
  isExisting?: boolean;
  deleted?: boolean;
}

function getUrlOrigin(rawUrl: string | null | undefined): string {
  if (!rawUrl) return '';
  try {
    return new URL(rawUrl.trim()).origin;
  } catch {
    return '';
  }
}

/**
 * Clean Minimal Flat Extensions Manager (Dynamic Right Tab 1):
 * - Sub-tabs: Skills / MCP / 预设与世界书 (borderless)
 * - Top subtle auto-injected token budget hint
 * - Flat readable rows with per-item independent enabled switch & pull/auto toggle + inline edit drawer
 */
export function ExtensionsTab({ projectId }: { projectId: string | null }) {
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

  // MCP 3-transport draft (strictly honors extra="forbid" backend schema)
  const [mcpDraft, setMcpDraft] = useState<{
    name: string;
    transport: McpTransport;
    url: string;
    command: string;
    argsText: string;
    cwd: string;
    kvRows: McpKvRow[];
    confirmHeaderReuse: boolean;
  }>({
    name: '',
    transport: 'streamable_http',
    url: '',
    command: '',
    argsText: '',
    cwd: '',
    kvRows: [],
    confirmHeaderReuse: false,
  });
  const [testingMcpId, setTestingMcpId] = useState<string | null>(null);
  const [mcpTestResults, setMcpTestResults] = useState<Record<string, McpConnectionTestOut>>({});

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
    const kvSource = m.transport === 'stdio' ? (m.env ?? {}) : (m.headers ?? {});
    setMcpDraft({
      name: m.name,
      transport: m.transport,
      url: m.url ?? '',
      command: m.command ?? '',
      argsText: (m.args ?? []).join(' '),
      cwd: m.cwd ?? '',
      kvRows: Object.entries(kvSource).map(([key, value]) => ({
        key,
        value,
        isExisting: true,
        deleted: false,
      })),
      confirmHeaderReuse: false,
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
    setMcpDraft({
      name: '',
      transport: 'streamable_http',
      url: '',
      command: '',
      argsText: '',
      cwd: '',
      kvRows: [],
      confirmHeaderReuse: false,
    });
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

  const handleTestMcp = async (m: McpExtensionOut) => {
    setTestingMcpId(m.id);
    try {
      const res = await testMcpExtensionApi(m.id);
      setMcpTestResults((prev) => ({ ...prev, [m.id]: res }));
      if (res.status === 'ok') {
        showToast(
          `MCP「${m.name}」连接成功（${res.elapsed_ms}ms，发现 ${res.tools.length} 个工具）`,
          'success',
        );
      } else {
        showToast(res.message || `MCP「${m.name}」连接失败`, 'error');
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '测试连接失败';
      setMcpTestResults((prev) => ({
        ...prev,
        [m.id]: {
          status: 'failed',
          transport: m.transport,
          elapsed_ms: 0,
          tools: [],
          stage: 'request',
          error_code: 'request_error',
          message: msg,
        },
      }));
      showToast(msg, 'error');
    } finally {
      setTestingMcpId(null);
    }
  };

  const handleSaveMcp = async (existing?: McpExtensionOut) => {
    const name = mcpDraft.name.trim();
    if (!name) {
      showToast('请填写 MCP 服务名称', 'error');
      return;
    }

    const args = mcpDraft.argsText
      .trim()
      .split(/\s+/)
      .filter(Boolean);

    if (mcpDraft.transport === 'stdio' && !mcpDraft.command.trim()) {
      showToast('Stdio 传输必须填写启动命令（如 npx / python / uvx）', 'error');
      return;
    }
    if (mcpDraft.transport !== 'stdio' && !/^https?:\/\//i.test(mcpDraft.url.trim())) {
      showToast('远程 MCP 必须填写以 http:// 或 https:// 开头的服务地址', 'error');
      return;
    }

    try {
      if (existing) {
        const kvPatch: Record<string, string | null> = {};
        for (const row of mcpDraft.kvRows) {
          const k = row.key.trim();
          if (!k) continue;
          if (row.deleted) {
            kvPatch[k] = null;
          } else if (row.value !== MCP_SECRET_MASK) {
            kvPatch[k] = row.value;
          }
        }

        const originChanged =
          mcpDraft.transport !== 'stdio' &&
          existing.transport !== 'stdio' &&
          getUrlOrigin(existing.url) !== '' &&
          getUrlOrigin(mcpDraft.url) !== '' &&
          getUrlOrigin(existing.url) !== getUrlOrigin(mcpDraft.url);
        const hasStoredHeaders = Object.keys(existing.headers ?? {}).length > 0;

        const patch: McpExtensionUpdate =
          mcpDraft.transport === 'stdio'
            ? {
                name,
                transport: 'stdio',
                command: mcpDraft.command.trim(),
                args,
                cwd: mcpDraft.cwd.trim() || null,
                ...(Object.keys(kvPatch).length > 0 ? { env: kvPatch } : {}),
              }
            : {
                name,
                transport: mcpDraft.transport,
                url: mcpDraft.url.trim(),
                ...(Object.keys(kvPatch).length > 0 ? { headers: kvPatch } : {}),
                ...(originChanged && hasStoredHeaders && mcpDraft.confirmHeaderReuse
                  ? { confirm_header_reuse: true }
                  : {}),
              };
        await updateMcp(existing.id, patch);
        setExpandedId(null);
        showToast('已更新 MCP 服务', 'success');
      } else {
        const kvCreate: Record<string, string> = {};
        for (const row of mcpDraft.kvRows) {
          const k = row.key.trim();
          if (!k || row.deleted) continue;
          kvCreate[k] = row.value;
        }
        const createPayload: McpExtensionCreate =
          mcpDraft.transport === 'stdio'
            ? {
                name,
                transport: 'stdio',
                command: mcpDraft.command.trim(),
                args,
                cwd: mcpDraft.cwd.trim() || null,
                env: kvCreate,
              }
            : {
                name,
                transport: mcpDraft.transport,
                url: mcpDraft.url.trim(),
                headers: kvCreate,
              };
        await createMcp(createPayload);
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

  const renderMcpFormFields = (existing?: McpExtensionOut) => {
    const isStdio = mcpDraft.transport === 'stdio';
    const kvLabel = isStdio ? '环境变量 (Env)' : '请求头 (Headers)';
    const originChanged =
      Boolean(existing) &&
      !isStdio &&
      existing!.transport !== 'stdio' &&
      getUrlOrigin(existing!.url) !== '' &&
      getUrlOrigin(mcpDraft.url) !== '' &&
      getUrlOrigin(existing!.url) !== getUrlOrigin(mcpDraft.url) &&
      Object.keys(existing!.headers ?? {}).length > 0;

    return (
      <div className="space-y-2.5">
        <div className="flex gap-2">
          <input
            type="text"
            data-testid="mcp-form-name"
            placeholder="服务名称"
            value={mcpDraft.name}
            onChange={(e) => setMcpDraft((m) => ({ ...m, name: e.target.value }))}
            className="h-9 flex-1 rounded-[9px] px-3 text-[13px] outline-none"
            style={{ backgroundColor: 'var(--bg-surface)' }}
          />
          <select
            data-testid="mcp-form-transport"
            value={mcpDraft.transport}
            onChange={(e) => {
              const nextTransport = e.target.value as McpTransport;
              setMcpDraft((m) => ({
                ...m,
                transport: nextTransport,
                kvRows:
                  (m.transport === 'stdio') !== (nextTransport === 'stdio') ? [] : m.kvRows,
              }));
            }}
            className="h-9 rounded-[9px] px-2.5 font-mono text-[12px] outline-none"
            style={{ backgroundColor: 'var(--bg-surface)' }}
          >
            <option value="streamable_http">Streamable HTTP</option>
            <option value="sse">SSE</option>
            <option value="stdio">Stdio</option>
          </select>
        </div>

        {isStdio ? (
          <div className="space-y-2">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                type="text"
                data-testid="mcp-form-command"
                placeholder="可执行命令（如 npx / python / uvx）"
                value={mcpDraft.command}
                onChange={(e) => setMcpDraft((m) => ({ ...m, command: e.target.value }))}
                className="h-9 w-full rounded-[9px] px-3 font-mono text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)' }}
              />
              <input
                type="text"
                data-testid="mcp-form-args"
                placeholder="命令参数（空格分隔，如 -y @mcp/server）"
                value={mcpDraft.argsText}
                onChange={(e) => setMcpDraft((m) => ({ ...m, argsText: e.target.value }))}
                className="h-9 w-full rounded-[9px] px-3 font-mono text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)' }}
              />
            </div>
            <input
              type="text"
              data-testid="mcp-form-cwd"
              placeholder="工作目录 cwd（可选，留空默认项目根）"
              value={mcpDraft.cwd}
              onChange={(e) => setMcpDraft((m) => ({ ...m, cwd: e.target.value }))}
              className="h-8 w-full rounded-[8px] px-3 font-mono text-[12px] outline-none"
              style={{ backgroundColor: 'var(--bg-surface)' }}
            />
          </div>
        ) : (
          <div className="space-y-2">
            <input
              type="url"
              data-testid="mcp-form-url"
              placeholder={
                mcpDraft.transport === 'streamable_http'
                  ? '服务地址（如 https://mcp.example.com/mcp）'
                  : '服务地址（如 https://mcp.example.com/sse）'
              }
              value={mcpDraft.url}
              onChange={(e) => setMcpDraft((m) => ({ ...m, url: e.target.value }))}
              className="h-9 w-full rounded-[9px] px-3 font-mono text-[12px] outline-none"
              style={{ backgroundColor: 'var(--bg-surface)' }}
            />
            {originChanged && (
              <label
                className="flex items-start gap-2 rounded-[8px] px-2.5 py-2 text-[11.5px]"
                style={{
                  backgroundColor: 'var(--accent-amber-soft)',
                  color: 'var(--accent-amber-solid)',
                }}
              >
                <input
                  type="checkbox"
                  checked={mcpDraft.confirmHeaderReuse}
                  onChange={(e) =>
                    setMcpDraft((m) => ({ ...m, confirmHeaderReuse: e.target.checked }))
                  }
                  className="mt-0.5"
                />
                <span>检测到服务器域名变更，确认将已保存的 Headers 密钥复用至新地址</span>
              </label>
            )}
          </div>
        )}

        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="text-[11.5px] font-medium" style={{ color: 'var(--fg-muted)' }}>
              {kvLabel}
            </span>
            <button
              type="button"
              onClick={() =>
                setMcpDraft((m) => ({
                  ...m,
                  kvRows: [...m.kvRows, { key: '', value: '' }],
                }))
              }
              className="inline-flex items-center gap-0.5 rounded-[6px] px-1.5 py-0.5 text-[11px] hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--accent-cobalt-solid)' }}
            >
              <Plus size={11} />
              <span>添加项</span>
            </button>
          </div>
          {mcpDraft.kvRows.map((row, idx) => (
            <div
              key={`${idx}-${row.isExisting ? 'ex' : 'new'}`}
              className="flex items-center gap-1.5"
              style={{ opacity: row.deleted ? 0.45 : 1 }}
            >
              <input
                type="text"
                disabled={row.deleted}
                placeholder={isStdio ? 'ENV_KEY' : 'Authorization'}
                value={row.key}
                onChange={(e) =>
                  setMcpDraft((m) => ({
                    ...m,
                    kvRows: m.kvRows.map((r, i) => (i === idx ? { ...r, key: e.target.value } : r)),
                  }))
                }
                className="h-8 w-[38%] rounded-[7px] px-2 font-mono text-[11.5px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)' }}
              />
              <input
                type="text"
                disabled={row.deleted}
                placeholder={
                  row.value === MCP_SECRET_MASK ? `已加密保存 (${MCP_SECRET_MASK})` : '值'
                }
                value={row.value}
                onChange={(e) =>
                  setMcpDraft((m) => ({
                    ...m,
                    kvRows: m.kvRows.map((r, i) =>
                      i === idx ? { ...r, value: e.target.value } : r,
                    ),
                  }))
                }
                className="h-8 flex-1 rounded-[7px] px-2 font-mono text-[11.5px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)' }}
              />
              <button
                type="button"
                onClick={() =>
                  setMcpDraft((m) => ({
                    ...m,
                    kvRows: row.isExisting
                      ? m.kvRows.map((r, i) => (i === idx ? { ...r, deleted: !r.deleted } : r))
                      : m.kvRows.filter((_, i) => i !== idx),
                  }))
                }
                title={row.deleted ? '撤销删除' : '删除此项'}
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] hover:bg-[var(--hover-wash)]"
                style={{
                  color: row.deleted ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
                }}
              >
                {row.deleted ? <RotateCcw size={12} /> : <X size={12} />}
              </button>
            </div>
          ))}
        </div>
      </div>
    );
  };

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
                className="rounded-[8px] px-2.5 py-1.5 text-[12.5px] transition-colors hover:bg-[var(--hover-wash)]"
                style={{
                  backgroundColor: active ? 'var(--bg-active)' : undefined,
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
                    className="rounded-[7px] px-2 py-0.5 transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor:
                        plCreateKind === 'preset' ? 'var(--bg-surface)' : undefined,
                      color:
                        plCreateKind === 'preset' ? 'var(--fg-primary)' : 'var(--fg-muted)',
                    }}
                  >
                    预设/角色
                  </button>
                  <button
                    type="button"
                    onClick={() => setPlCreateKind('lorebook')}
                    className="rounded-[7px] px-2 py-0.5 transition-colors hover:bg-[var(--hover-wash)]"
                    style={{
                      backgroundColor:
                        plCreateKind === 'lorebook' ? 'var(--bg-surface)' : undefined,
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
                {renderMcpFormFields()}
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
                    data-testid="mcp-save-create-btn"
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
        {subTab === 'skills' && projectId && <ProjectSkillsList key={projectId} projectId={projectId} />}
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
                const testResult = mcpTestResults[m.id] ?? null;
                const isTesting = testingMcpId === m.id;
                return (
                  <div key={m.id} data-testid={`mcp-item-${m.id}`} className="py-3">
                    <div className="flex items-center justify-between gap-2.5">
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
                            {m.url ||
                              [m.command, ...(m.args ?? [])].filter(Boolean).join(' ') ||
                              '未填写端点'}
                          </div>
                        </div>
                      </button>

                      <div className="flex shrink-0 items-center gap-2">
                        <button
                          type="button"
                          data-testid={`mcp-test-btn-${m.id}`}
                          disabled={isTesting}
                          onClick={() => void handleTestMcp(m)}
                          title="测试 MCP 连通性与发现工具"
                          className="inline-flex h-7 items-center gap-1 rounded-[7px] px-2 text-[11.5px] transition-colors hover:bg-[var(--hover-wash-strong)] disabled:opacity-50"
                          style={{
                            backgroundColor: 'var(--bg-subtle)',
                            color: 'var(--fg-secondary)',
                          }}
                        >
                          {isTesting ? (
                            <Loader2 size={12} className="animate-rev-spin" />
                          ) : (
                            <Plug size={12} />
                          )}
                          <span>{isTesting ? '测试中' : '测试连接'}</span>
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
                    </div>

                    {testResult && (
                      <div
                        data-testid={`mcp-test-result-${m.id}`}
                        className="mt-2 rounded-[9px] px-3 py-2 text-[11.5px]"
                        style={{
                          backgroundColor:
                            testResult.status === 'ok'
                              ? 'var(--accent-emerald-soft)'
                              : 'var(--accent-coral-soft)',
                          color:
                            testResult.status === 'ok'
                              ? 'var(--accent-emerald-solid)'
                              : 'var(--accent-coral-solid)',
                        }}
                      >
                        <div className="flex items-center justify-between gap-2 font-medium">
                          <span className="flex items-center gap-1.5">
                            {testResult.status === 'ok' ? (
                              <CheckCircle2 size={13} />
                            ) : (
                              <XCircle size={13} />
                            )}
                            <span>
                              {testResult.status === 'ok'
                                ? `连接正常 · 发现 ${testResult.tools.length} 个工具`
                                : `连接失败${testResult.stage ? ` [${testResult.stage}]` : ''}${testResult.error_code ? ` (${testResult.error_code})` : ''}`}
                            </span>
                          </span>
                          <span className="tabular-nums font-mono text-[11px]">
                            {testResult.elapsed_ms}ms
                          </span>
                        </div>
                        {testResult.message && (
                          <div className="mt-1 break-words opacity-90">{testResult.message}</div>
                        )}
                        {testResult.tools.length > 0 && (
                          <div className="mt-1.5 flex flex-wrap gap-1">
                            {testResult.tools.slice(0, 12).map((t) => (
                              <span
                                key={t}
                                className="rounded-full px-2 py-0.5 font-mono text-[10.5px]"
                                style={{
                                  backgroundColor: 'var(--bg-surface)',
                                  color: 'var(--fg-primary)',
                                }}
                              >
                                {t}
                              </span>
                            ))}
                            {testResult.tools.length > 12 && (
                              <span className="text-[10.5px] opacity-80">
                                +{testResult.tools.length - 12}
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    )}

                    {isOpen && (
                      <div
                        className="mt-3 space-y-2.5 rounded-[12px] p-3"
                        style={{ backgroundColor: 'var(--bg-subtle)' }}
                      >
                        {renderMcpFormFields(m)}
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
