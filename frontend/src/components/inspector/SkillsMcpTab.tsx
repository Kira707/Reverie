import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Check,
  Plug,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
  UserCircle2,
} from 'lucide-react';
import { useRuntimeConfigStore } from '@/stores/runtimeConfigStore';
import { useUiStore } from '@/stores/uiStore';
import type { RuntimeConfigKind } from '@/types/api';

type SubSection = 'skills' | 'mcp' | 'presets';

interface SkillsMcpTabProps {
  onCreateSessionWithPreset?: (presetId: string, presetName: string) => void;
}

/**
 * Inspector Tab 4: Skills Hot-Scan, MCP Bridges, and Presets/Character/Lorebook (§4.4 Tab 4).
 */
export function SkillsMcpTab({ onCreateSessionWithPreset }: SkillsMcpTabProps) {
  const {
    skills,
    diagnostics,
    configs,
    skillsMode,
    selectedPresetId,
    loadingSkills,
    loadingConfigs,
    setSkillsMode,
    setSelectedPresetId,
    fetchSkills,
    fetchConfigs,
    createConfig,
    updateConfig,
    deleteConfig,
  } = useRuntimeConfigStore();
  const { showToast } = useUiStore();

  const [section, setSection] = useState<SubSection>('skills');

  // MCP Add Form
  const [showMcpForm, setShowMcpForm] = useState(false);
  const [mcpName, setMcpName] = useState('');
  const [mcpTransport, setMcpTransport] = useState<'sse' | 'streamable_http' | 'stdio'>('sse');
  const [mcpUrl, setMcpUrl] = useState('');
  const [mcpCommand, setMcpCommand] = useState('');

  // Preset / Character / Lorebook Add Form
  const [showExtForm, setShowExtForm] = useState(false);
  const [extKind, setExtKind] = useState<Exclude<RuntimeConfigKind, 'mcp_server'>>('lorebook');
  const [extName, setExtName] = useState('');
  const [extKeywords, setExtKeywords] = useState('');
  const [extContent, setExtContent] = useState('');

  useEffect(() => {
    void fetchSkills();
    void fetchConfigs();
  }, [fetchSkills, fetchConfigs]);

  const mcpConfigs = configs.filter((c) => c.kind === 'mcp_server');
  const presetConfigs = configs.filter(
    (c) => c.kind === 'character' || c.kind === 'preset' || c.kind === 'lorebook',
  );

  const handleAddMcp = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!mcpName.trim()) return;
    try {
      await createConfig({
        kind: 'mcp_server',
        name: mcpName.trim(),
        enabled: true,
        payload:
          mcpTransport === 'stdio'
            ? { transport: 'stdio', command: mcpCommand.trim(), args: [], permission: 'exec' }
            : { transport: mcpTransport, url: mcpUrl.trim(), permission: 'exec' },
      });
      setMcpName('');
      setMcpUrl('');
      setMcpCommand('');
      setShowMcpForm(false);
      showToast('MCP Server 桥接配置已保存', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存 MCP 配置失败', 'error');
    }
  };

  const handleAddExtension = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!extName.trim() || !extContent.trim()) return;
    try {
      let payload: Record<string, unknown>;
      if (extKind === 'lorebook') {
        const keys = extKeywords
          .split(/[,，;；]/)
          .map((k) => k.trim())
          .filter(Boolean);
        payload = {
          entries: [
            {
              name: extName.trim(),
              keys: keys.length > 0 ? keys : [extName.trim()],
              content: extContent.trim(),
              enabled: true,
              priority: 10,
            },
          ],
        };
      } else if (extKind === 'character') {
        payload = {
          name: extName.trim(),
          system_prompt: extContent.trim(),
          description: extKeywords.trim(),
        };
      } else {
        payload = {
          name: extName.trim(),
          system_prefix: extContent.trim(),
        };
      }

      await createConfig({
        kind: extKind,
        name: extName.trim(),
        enabled: true,
        payload,
      });
      setExtName('');
      setExtKeywords('');
      setExtContent('');
      setShowExtForm(false);
      showToast(`已创建 ${extKind} 扩展配置`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '创建配置失败', 'error');
    }
  };

  return (
    <div className="flex h-full flex-col overflow-hidden" data-testid="skills-mcp-tab">
      {/* Sub-navigation Pills */}
      <div
        className="flex shrink-0 items-center justify-between gap-1.5 px-3 py-2"
        style={{ borderBottom: '1px solid var(--border-subtle)' }}
      >
        <div className="flex items-center gap-1">
          {(
            [
              { id: 'skills', label: `Skills (${skills.length})` },
              { id: 'mcp', label: `MCP (${mcpConfigs.length})` },
              { id: 'presets', label: `预设/世界书 (${presetConfigs.length})` },
            ] as const
          ).map((item) => {
            const active = section === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setSection(item.id)}
                className="rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors"
                style={{
                  backgroundColor: active ? 'var(--bg-tonal-4)' : 'var(--bg-tonal-0)',
                  border: `1px solid ${active ? 'var(--border-strong)' : 'var(--border-subtle)'}`,
                  color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                }}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <button
          type="button"
          onClick={() => {
            void fetchSkills();
            void fetchConfigs();
          }}
          title="热扫描本地技能与刷新配置"
          className="rounded p-1 hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-muted)' }}
        >
          <RefreshCw
            size={12}
            className={loadingSkills || loadingConfigs ? 'animate-rev-spin' : undefined}
          />
        </button>
      </div>

      {/* Body */}
      <div className="rev-scroll flex-1 space-y-3 overflow-y-auto p-3">
        {/* Top Coral Diagnostics Banner for malformed SKILL.md (§4.4 Tab 4) */}
        {diagnostics.length > 0 && (
          <div
            data-testid="skill-diagnostics-banner"
            className="space-y-1 rounded-[10px] p-3 text-[11.5px]"
            style={{
              backgroundColor: 'var(--accent-coral-soft)',
              border: '1px solid var(--accent-coral-border)',
              color: 'var(--accent-coral-solid)',
            }}
          >
            <div className="flex items-center gap-1.5 font-semibold">
              <AlertTriangle size={13} />
              <span>SKILL.md 解析诊断告警 ({diagnostics.length})</span>
            </div>
            {diagnostics.map((d, idx) => (
              <div key={`${d.path}-${d.line_no}-${idx}`} className="font-mono text-[11px]">
                {d.path}:{d.line_no} — <span style={{ color: 'var(--fg-primary)' }}>{d.message}</span>
              </div>
            ))}
          </div>
        )}

        {/* Section 1: Skills Hot-Scan */}
        {section === 'skills' && (
          <div className="space-y-2.5">
            <div className="optical-card flex items-center justify-between gap-2 rounded-[10px] px-3 py-2">
              <span className="text-[11.5px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                技能加载策略
              </span>
              <div
                className="flex items-center rounded-[6px] p-0.5 text-[11px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                }}
              >
                <button
                  type="button"
                  onClick={() => setSkillsMode('pull')}
                  className="rounded-[4px] px-2 py-0.5 font-medium"
                  style={{
                    backgroundColor: skillsMode === 'pull' ? 'var(--bg-tonal-4)' : 'transparent',
                    color: skillsMode === 'pull' ? 'var(--fg-primary)' : 'var(--fg-muted)',
                  }}
                >
                  Pull 按需
                </button>
                <button
                  type="button"
                  onClick={() => setSkillsMode('auto')}
                  className="rounded-[4px] px-2 py-0.5 font-medium"
                  style={{
                    backgroundColor: skillsMode === 'auto' ? 'var(--bg-tonal-4)' : 'transparent',
                    color: skillsMode === 'auto' ? 'var(--accent-emerald-solid)' : 'var(--fg-muted)',
                  }}
                >
                  Auto-Inject
                </button>
              </div>
            </div>

            {skills.length === 0 ? (
              <div
                className="rounded-[10px] p-4 text-center text-[12px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                  color: 'var(--fg-placeholder)',
                }}
              >
                未扫描到可用技能包
              </div>
            ) : (
              skills.map((skill) => (
                <div
                  key={skill.name}
                  data-testid="skill-item-card"
                  className="optical-card space-y-1.5 rounded-[10px] p-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <Sparkles size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
                      <span className="font-mono text-[12.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
                        {skill.name}
                      </span>
                    </div>
                    <span
                      className="rounded-full px-2 py-0.5 font-mono text-[10px] uppercase"
                      style={{
                        backgroundColor:
                          skill.mode === 'auto'
                            ? 'var(--accent-emerald-soft)'
                            : 'var(--accent-cobalt-soft)',
                        color:
                          skill.mode === 'auto'
                            ? 'var(--accent-emerald-solid)'
                            : 'var(--accent-cobalt-solid)',
                      }}
                    >
                      {skill.mode}
                    </span>
                  </div>

                  <p className="text-[12px] leading-snug" style={{ color: 'var(--fg-secondary)' }}>
                    {skill.description}
                  </p>

                  {skill.triggers.length > 0 && (
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {skill.triggers.map((t) => (
                        <span
                          key={t}
                          className="rounded-[4px] px-1.5 py-0.5 font-mono text-[10px]"
                          style={{
                            backgroundColor: 'var(--bg-tonal-0)',
                            border: '1px solid var(--border-subtle)',
                            color: 'var(--fg-muted)',
                          }}
                        >
                          {t}
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="tabular-nums flex items-center justify-between pt-1 font-mono text-[10.5px]" style={{ color: 'var(--fg-placeholder)' }}>
                    <span>
                      scripts: {skill.scripts.length} · refs: {skill.references.length}
                    </span>
                    <span className="truncate max-w-[160px]" title={skill.source_path}>
                      {skill.source_path}
                    </span>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* Section 2: MCP Bridges */}
        {section === 'mcp' && (
          <div className="space-y-2.5">
            <button
              type="button"
              onClick={() => setShowMcpForm((v) => !v)}
              className="optical-card flex h-8 w-full items-center justify-center gap-1.5 rounded-[8px] text-[12px] font-medium hover:bg-[var(--bg-tonal-4)]"
              style={{ color: 'var(--accent-iris-solid)' }}
            >
              <Plus size={13} />
              <span>添加外部 MCP Server 桥接</span>
            </button>

            {showMcpForm && (
              <form
                onSubmit={handleAddMcp}
                className="optical-card space-y-2 rounded-[10px] p-3"
              >
                <div className="grid grid-cols-2 gap-2">
                  <input
                    type="text"
                    value={mcpName}
                    onChange={(e) => setMcpName(e.target.value)}
                    placeholder="Server 名称（如 docs）"
                    className="h-8 rounded-[6px] px-2 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  />
                  <select
                    value={mcpTransport}
                    onChange={(e) =>
                      setMcpTransport(e.target.value as 'sse' | 'streamable_http' | 'stdio')
                    }
                    className="h-8 rounded-[6px] px-2 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  >
                    <option value="sse">SSE</option>
                    <option value="streamable_http">Streamable HTTP</option>
                    <option value="stdio">Stdio</option>
                  </select>
                </div>

                {mcpTransport === 'stdio' ? (
                  <input
                    type="text"
                    value={mcpCommand}
                    onChange={(e) => setMcpCommand(e.target.value)}
                    placeholder="命令（如 npx -y @modelcontextprotocol/server-filesystem）"
                    className="h-8 w-full rounded-[6px] px-2 font-mono text-[11.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  />
                ) : (
                  <input
                    type="url"
                    value={mcpUrl}
                    onChange={(e) => setMcpUrl(e.target.value)}
                    placeholder="端点 URL（如 http://127.0.0.1:9001/sse）"
                    className="h-8 w-full rounded-[6px] px-2 font-mono text-[11.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  />
                )}

                <div className="flex justify-end gap-1.5">
                  <button
                    type="button"
                    onClick={() => setShowMcpForm(false)}
                    className="h-7 rounded-[6px] px-2.5 text-[11.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    className="h-7 rounded-[6px] px-3 text-[11.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-iris-solid)' }}
                  >
                    保存桥接
                  </button>
                </div>
              </form>
            )}

            {mcpConfigs.length === 0 ? (
              <div
                className="rounded-[10px] p-4 text-center text-[12px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                  color: 'var(--fg-placeholder)',
                }}
              >
                尚未挂载外部 MCP Server；挂载后工具将自动以 mcp:&lt;server&gt; 注入 ToolRegistry。
              </div>
            ) : (
              mcpConfigs.map((cfg) => {
                const transport = String(cfg.payload?.transport ?? 'sse');
                const endpoint = String(cfg.payload?.url ?? cfg.payload?.command ?? '');
                return (
                  <div key={cfg.id} className="optical-card space-y-1.5 rounded-[10px] p-3">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        <Plug size={13} style={{ color: 'var(--accent-iris-solid)' }} />
                        <span className="truncate font-mono text-[12.5px] font-semibold">
                          mcp:{cfg.name}
                        </span>
                        <span
                          className="rounded px-1.5 py-0.5 font-mono text-[10px] uppercase"
                          style={{ backgroundColor: 'var(--bg-tonal-0)', color: 'var(--fg-muted)' }}
                        >
                          {transport}
                        </span>
                      </div>
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => void updateConfig(cfg.id, { enabled: !cfg.enabled })}
                          className="rounded-[5px] px-2 py-0.5 text-[10.5px]"
                          style={{
                            backgroundColor: cfg.enabled
                              ? 'var(--accent-emerald-soft)'
                              : 'var(--bg-tonal-0)',
                            color: cfg.enabled
                              ? 'var(--accent-emerald-solid)'
                              : 'var(--fg-muted)',
                          }}
                        >
                          {cfg.enabled ? '已启用' : '已停用'}
                        </button>
                        <button
                          type="button"
                          onClick={() => void deleteConfig(cfg.id)}
                          className="rounded p-1 hover:bg-[var(--hover-wash)]"
                          style={{ color: 'var(--fg-muted)' }}
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    </div>
                    {endpoint && (
                      <div className="truncate font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                        {endpoint}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* Section 3: Presets, Character Card V2 & Lorebook */}
        {section === 'presets' && (
          <div className="space-y-2.5">
            <button
              type="button"
              data-testid="add-runtime-ext-btn"
              onClick={() => setShowExtForm((v) => !v)}
              className="optical-card flex h-8 w-full items-center justify-center gap-1.5 rounded-[8px] text-[12px] font-medium hover:bg-[var(--bg-tonal-4)]"
              style={{ color: 'var(--accent-emerald-solid)' }}
            >
              <Plus size={13} />
              <span>新建世界书 / 角色卡 V2 / 预设</span>
            </button>

            {showExtForm && (
              <form
                onSubmit={handleAddExtension}
                className="optical-card space-y-2 rounded-[10px] p-3"
              >
                <div className="grid grid-cols-2 gap-2">
                  <select
                    value={extKind}
                    onChange={(e) =>
                      setExtKind(e.target.value as Exclude<RuntimeConfigKind, 'mcp_server'>)
                    }
                    className="h-8 rounded-[6px] px-2 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  >
                    <option value="lorebook">Lorebook 世界书（尾部触发注入）</option>
                    <option value="character">Character Card V2 角色卡</option>
                    <option value="preset">Prompt Preset 系统预设</option>
                  </select>
                  <input
                    type="text"
                    data-testid="ext-name-input"
                    value={extName}
                    onChange={(e) => setExtName(e.target.value)}
                    placeholder="名称（如：学术规范词条）"
                    className="h-8 rounded-[6px] px-2 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  />
                </div>

                {extKind !== 'preset' && (
                  <input
                    type="text"
                    data-testid="ext-keywords-input"
                    value={extKeywords}
                    onChange={(e) => setExtKeywords(e.target.value)}
                    placeholder={
                      extKind === 'lorebook'
                        ? '触发关键词（逗号分隔，如：基准, benchmark, 评测）'
                        : '角色简述（可选）'
                    }
                    className="h-8 w-full rounded-[6px] px-2 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                  />
                )}

                <textarea
                  rows={3}
                  data-testid="ext-content-input"
                  value={extContent}
                  onChange={(e) => setExtContent(e.target.value)}
                  placeholder={
                    extKind === 'lorebook'
                      ? '命中关键词时以 context/injected 尾部注入的知识正文…'
                      : '系统人设 / 前缀提示词正文…'
                  }
                  className="w-full resize-none rounded-[6px] p-2 text-[12px] outline-none"
                  style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
                />

                <div className="flex justify-end gap-1.5">
                  <button
                    type="button"
                    onClick={() => setShowExtForm(false)}
                    className="h-7 rounded-[6px] px-2.5 text-[11.5px] hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    data-testid="ext-submit-btn"
                    className="h-7 rounded-[6px] px-3 text-[11.5px] font-medium text-white"
                    style={{ backgroundColor: 'var(--accent-emerald-solid)' }}
                  >
                    保存并启用
                  </button>
                </div>
              </form>
            )}

            {presetConfigs.length === 0 ? (
              <div
                className="rounded-[10px] p-4 text-center text-[12px]"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                  color: 'var(--fg-placeholder)',
                }}
              >
                暂无已保存的角色卡、预设或世界书；新建启用的 Lorebook 将在提问命中关键词时于尾部安全注入。
              </div>
            ) : (
              presetConfigs.map((cfg) => {
                const isSelected = selectedPresetId === cfg.id;
                const isLore = cfg.kind === 'lorebook';
                return (
                  <div
                    key={cfg.id}
                    data-testid="runtime-config-card"
                    className="optical-card space-y-1.5 rounded-[10px] p-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        {isLore ? (
                          <BookOpen size={13} style={{ color: 'var(--accent-emerald-solid)' }} />
                        ) : (
                          <UserCircle2 size={13} style={{ color: 'var(--accent-cobalt-solid)' }} />
                        )}
                        <span className="truncate text-[12.5px] font-semibold">{cfg.name}</span>
                        <span
                          className="rounded px-1.5 py-0.5 font-mono text-[10px] uppercase"
                          style={{ backgroundColor: 'var(--bg-tonal-0)', color: 'var(--fg-muted)' }}
                        >
                          {cfg.kind}
                        </span>
                      </div>

                      <div className="flex items-center gap-1">
                        {!isLore && onCreateSessionWithPreset && (
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedPresetId(cfg.id);
                              onCreateSessionWithPreset(cfg.id, cfg.name);
                            }}
                            className="inline-flex items-center gap-0.5 rounded-[5px] px-2 py-0.5 text-[10.5px]"
                            style={{
                              backgroundColor: isSelected
                                ? 'var(--accent-cobalt-soft)'
                                : 'var(--bg-tonal-0)',
                              color: isSelected
                                ? 'var(--accent-cobalt-solid)'
                                : 'var(--fg-secondary)',
                            }}
                          >
                            {isSelected && <Check size={10} />}
                            <span>用此预设开会话</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => void updateConfig(cfg.id, { enabled: !cfg.enabled })}
                          className="rounded-[5px] px-2 py-0.5 text-[10.5px]"
                          style={{
                            backgroundColor: cfg.enabled
                              ? 'var(--accent-emerald-soft)'
                              : 'var(--bg-tonal-0)',
                            color: cfg.enabled
                              ? 'var(--accent-emerald-solid)'
                              : 'var(--fg-muted)',
                          }}
                        >
                          {cfg.enabled ? '启用' : '停用'}
                        </button>
                        <button
                          type="button"
                          onClick={() => void deleteConfig(cfg.id)}
                          className="rounded p-1 hover:bg-[var(--hover-wash)]"
                          style={{ color: 'var(--fg-muted)' }}
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        )}
      </div>
    </div>
  );
}
