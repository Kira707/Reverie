import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowLeft,
  Brain,
  Check,
  CheckCircle2,
  Cpu,
  Eye,
  EyeOff,
  Loader2,
  LogOut,
  Monitor,
  Moon,
  Palette,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sun,
  Trash2,
  User,
  X,
  XCircle,
} from 'lucide-react';
import { testWebSearchProviderApi } from '@/api/client';
import { UserAvatar } from '@/components/common/UserAvatar';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { MemoryPanel, type useMemory } from './MemoryPanel';
import { useAuthStore } from '@/stores/authStore';
import { useExtensionStore } from '@/stores/extensionStore';
import { useProjectStore } from '@/stores/projectStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type {
  DiscoveredModelOut,
  ModelCapabilityOverride,
  ProviderOut,
  ProviderProtocol,
  ThemePreference,
  ThinkingEffort,
  WebSearchProvider,
} from '@/types/api';
import type { SettingsSection } from '@/types/ui';

function buildEndpointPreview(baseUrl: string, protocol: ProviderProtocol): string {
  const clean = baseUrl.trim().replace(/\/+$/, '');
  if (!clean) {
    return protocol === 'anthropic'
      ? 'https://api.example.com/v1/messages'
      : 'https://api.example.com/v1/chat/completions';
  }
  if (protocol === 'anthropic') {
    return clean.endsWith('/v1') ? `${clean}/messages` : `${clean}/v1/messages`;
  }
  return `${clean}/chat/completions`;
}

/**
 * Full 4-section System Settings Modal (General / Agent / Model Services / Account & Logout).
 * Replaces legacy single-purpose BYOK modal with clean natural copy & 2-step provider setup.
 */
export function SystemSettingsModal({ memory }: { memory: ReturnType<typeof useMemory> }) {
  const navigate = useNavigate();
  const {
    settingsModalOpen,
    settingsSection,
    themePreference,
    closeSettings,
    setSettingsSection,
    setThemePreference,
    showToast,
  } = useUiStore();

  const {
    user,
    quota,
    providers,
    updateProfile,
    updateSettings,
    refreshProviders,
    addProvider,
    patchProvider,
    removeProvider,
    discoverModels,
    logout,
  } = useAuthStore();

  const resetProjects = useProjectStore((s) => s.reset);
  const resetSessions = useSessionStore((s) => s.reset);
  const resetExtensions = useExtensionStore((s) => s.reset);

  // Account profile form
  const [displayName, setDisplayName] = useState('');
  const [avatarUrl, setAvatarUrl] = useState('');
  const [savingProfile, setSavingProfile] = useState(false);

  // Provider 2-step flow state
  const [addStepOneOpen, setAddStepOneOpen] = useState(false);
  const [newProviderName, setNewProviderName] = useState('');
  const [newProviderProtocol, setNewProviderProtocol] = useState<ProviderProtocol>('openai');

  // Provider detail editor (either creating new or editing existing)
  const [editingProvider, setEditingProvider] = useState<{
    id: string | null;
    name: string;
    protocol: ProviderProtocol;
    baseUrl: string;
    apiKey: string;
    maskedKey: string | null;
    enabledModels: string[];
    modelCapabilities: Record<string, ModelCapabilityOverride>;
    isActive: boolean;
  } | null>(null);
  const [showKey, setShowKey] = useState(false);
  const [manualModelInput, setManualModelInput] = useState('');
  const [modelSearch, setModelSearch] = useState('');
  const [discoveredModels, setDiscoveredModels] = useState<DiscoveredModelOut[]>([]);
  const [discoverStatus, setDiscoverStatus] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [savingProvider, setSavingProvider] = useState(false);
  const [providerFormError, setProviderFormError] = useState<string | null>(null);

  // Agent settings: nullable max_steps + Web Search configuration
  const [maxStepsDraft, setMaxStepsDraft] = useState('');
  const [searxngUrlDraft, setSearxngUrlDraft] = useState('');
  const [bochaKeyDraft, setBochaKeyDraft] = useState('');
  const [tavilyKeyDraft, setTavilyKeyDraft] = useState('');
  const [exaKeyDraft, setExaKeyDraft] = useState('');
  const [savingWebSearch, setSavingWebSearch] = useState(false);
  const [probingProvider, setProbingProvider] = useState<WebSearchProvider | null>(null);
  const [probeResult, setProbeResult] = useState<{
    provider: WebSearchProvider;
    ok: boolean;
    message: string;
  } | null>(null);

  useEffect(() => {
    if (!settingsModalOpen) return;
    setDisplayName(user?.display_name || user?.username || '');
    setAvatarUrl(user?.avatar_url || '');
    setMaxStepsDraft(
      user?.preferences?.max_steps != null ? String(user.preferences.max_steps) : '',
    );
    setSearxngUrlDraft(user?.preferences?.searxng_url ?? '');
    setBochaKeyDraft('');
    setTavilyKeyDraft('');
    setExaKeyDraft('');
    setProbeResult(null);
    setAddStepOneOpen(false);
    setEditingProvider(null);
    setProviderFormError(null);
    setDiscoverStatus(null);
    setDiscoveredModels([]);
    void refreshProviders();
  }, [
    settingsModalOpen,
    user?.display_name,
    user?.username,
    user?.avatar_url,
    user?.preferences?.max_steps,
    user?.preferences?.searxng_url,
    refreshProviders,
  ]);

  const filteredDiscovered = useMemo(() => {
    const kw = modelSearch.trim().toLowerCase();
    if (!kw) return discoveredModels;
    return discoveredModels.filter((m) => m.id.toLowerCase().includes(kw));
  }, [discoveredModels, modelSearch]);

  if (!settingsModalOpen) return null;

  const prefs = user?.preferences;

  const handleThemeChange = async (next: ThemePreference) => {
    setThemePreference(next);
    try {
      await updateSettings({ theme: next });
    } catch {
      // Theme already applied locally
    }
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim()) {
      showToast('请输入显示名称', 'error');
      return;
    }
    setSavingProfile(true);
    try {
      await updateProfile({
        display_name: displayName.trim(),
        avatar_url: avatarUrl.trim() || null,
      });
      showToast('个人资料已更新', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '更新资料失败', 'error');
    } finally {
      setSavingProfile(false);
    }
  };

  const handleLogout = async () => {
    closeSettings();
    resetSessions();
    resetProjects();
    resetExtensions();
    await logout();
    navigate('/login', { replace: true });
  };

  const openStepOneAdd = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.currentTarget.focus();
    setNewProviderName('');
    setNewProviderProtocol('openai');
    setAddStepOneOpen(true);
  };

  const proceedToProviderDetail = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedName = newProviderName.trim();
    if (!trimmedName) {
      showToast('请填写服务商名称', 'error');
      return;
    }
    setAddStepOneOpen(false);
    setProviderFormError(null);
    setDiscoverStatus(null);
    setDiscoveredModels([]);
    setModelSearch('');
    setManualModelInput('');
    setShowKey(false);
    setEditingProvider({
      id: null,
      name: trimmedName,
      protocol: newProviderProtocol,
      baseUrl: '',
      apiKey: '',
      maskedKey: null,
      enabledModels: [],
      modelCapabilities: {},
      isActive: true,
    });
  };

  const openExistingProvider = (p: ProviderOut) => {
    if (p.is_builtin) return;
    setProviderFormError(null);
    setDiscoverStatus(null);
    setDiscoveredModels([]);
    setModelSearch('');
    setManualModelInput('');
    setShowKey(false);
    setEditingProvider({
      id: p.id,
      name: p.name,
      protocol: p.protocol,
      baseUrl: p.base_url,
      apiKey: '',
      maskedKey: p.masked_key,
      enabledModels: [...p.enabled_models],
      modelCapabilities: { ...(p.model_capabilities ?? {}) },
      isActive: p.is_active,
    });
  };

  const updateModelCapability = (
    modelId: string,
    field: keyof ModelCapabilityOverride,
    rawVal: string,
  ) => {
    setEditingProvider((prev) => {
      if (!prev) return prev;
      const trimmed = rawVal.trim();
      const parsed = trimmed ? Number.parseInt(trimmed, 10) : undefined;
      const current = { ...(prev.modelCapabilities[modelId] ?? {}) };
      if (parsed && Number.isFinite(parsed) && parsed > 0) {
        current[field] = parsed;
      } else {
        delete current[field];
      }
      const nextCaps = { ...prev.modelCapabilities };
      if (Object.keys(current).length > 0) {
        nextCaps[modelId] = current;
      } else {
        delete nextCaps[modelId];
      }
      return { ...prev, modelCapabilities: nextCaps };
    });
  };

  const handleCommitMaxSteps = async () => {
    const trimmed = maxStepsDraft.trim();
    if (!trimmed) {
      await updateSettings({ max_steps: null });
      return;
    }
    const parsed = Number.parseInt(trimmed, 10);
    if (!Number.isFinite(parsed) || parsed < 1) {
      showToast('最大步数请留空（无限制）或输入正整数', 'error');
      return;
    }
    await updateSettings({ max_steps: parsed });
  };

  const handleSaveWebSearch = async () => {
    setSavingWebSearch(true);
    try {
      const payload: Record<string, string | null | undefined> = {
        searxng_url: searxngUrlDraft.trim() || null,
      };
      if (bochaKeyDraft.trim()) payload.bocha_api_key = bochaKeyDraft.trim();
      if (tavilyKeyDraft.trim()) payload.tavily_api_key = tavilyKeyDraft.trim();
      if (exaKeyDraft.trim()) payload.exa_api_key = exaKeyDraft.trim();
      await updateSettings(payload);
      setBochaKeyDraft('');
      setTavilyKeyDraft('');
      setExaKeyDraft('');
      showToast('联网搜索配置已保存', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存搜索配置失败', 'error');
    } finally {
      setSavingWebSearch(false);
    }
  };

  const handleClearSearchKey = async (
    field: 'bocha_api_key' | 'tavily_api_key' | 'exa_api_key',
  ) => {
    try {
      await updateSettings({ [field]: null });
      showToast('已清除密钥', 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '清除密钥失败', 'error');
    }
  };

  const handleProbeWebSearch = async (provider: WebSearchProvider) => {
    setProbingProvider(provider);
    setProbeResult(null);
    try {
      const res = await testWebSearchProviderApi({ provider });
      setProbeResult({
        provider,
        ok: res.reachable,
        message: res.reachable
          ? `${provider} 连接正常（${res.status}）`
          : `${provider} 不可用（${res.status}）`,
      });
    } catch (err) {
      setProbeResult({
        provider,
        ok: false,
        message: err instanceof Error ? err.message : `${provider} 测试失败`,
      });
    } finally {
      setProbingProvider(null);
    }
  };

  const handleDiscoverModels = async () => {
    if (!editingProvider) return;
    setProviderFormError(null);
    setDiscoverStatus(null);

    if (!editingProvider.id && (!editingProvider.baseUrl.trim() || !editingProvider.apiKey.trim())) {
      setProviderFormError('拉取模型前请先填写 API 地址与 API Key');
      return;
    }

    setDiscovering(true);
    try {
      const res = await discoverModels(
        editingProvider.id && !editingProvider.apiKey.trim()
          ? { provider_id: editingProvider.id }
          : {
              protocol: editingProvider.protocol,
              base_url: editingProvider.baseUrl.trim(),
              api_key: editingProvider.apiKey.trim(),
            },
      );
      if (res.reachable) {
        setDiscoveredModels(res.models);
        setDiscoverStatus({
          ok: true,
          message: `连接成功（${res.latency_ms}ms），共获取 ${res.models.length} 个模型`,
        });
      } else {
        setDiscoverStatus({
          ok: false,
          message: res.error || '无法连接到该服务地址，请检查配置',
        });
      }
    } catch (err) {
      setDiscoverStatus({
        ok: false,
        message: err instanceof Error ? err.message : '测试连接失败',
      });
    } finally {
      setDiscovering(false);
    }
  };

  const toggleModelEnabled = (modelId: string) => {
    setEditingProvider((prev) => {
      if (!prev) return prev;
      const exists = prev.enabledModels.includes(modelId);
      return {
        ...prev,
        enabledModels: exists
          ? prev.enabledModels.filter((m) => m !== modelId)
          : [...prev.enabledModels, modelId],
      };
    });
  };

  const addManualModel = () => {
    const trimmed = manualModelInput.trim();
    if (!trimmed || !editingProvider) return;
    if (!editingProvider.enabledModels.includes(trimmed)) {
      setEditingProvider({
        ...editingProvider,
        enabledModels: [...editingProvider.enabledModels, trimmed],
      });
    }
    setManualModelInput('');
  };

  const handleSaveProvider = async () => {
    if (!editingProvider) return;
    setProviderFormError(null);

    if (!editingProvider.name.trim()) {
      setProviderFormError('请填写服务商名称');
      return;
    }
    if (!editingProvider.baseUrl.trim() || !/^https?:\/\//i.test(editingProvider.baseUrl.trim())) {
      setProviderFormError('请填写以 http:// 或 https:// 开头的 API 地址');
      return;
    }
    if (!editingProvider.id && !editingProvider.apiKey.trim()) {
      setProviderFormError('请填写 API Key');
      return;
    }

    setSavingProvider(true);
    try {
      if (editingProvider.id) {
        await patchProvider(editingProvider.id, {
          name: editingProvider.name.trim(),
          protocol: editingProvider.protocol,
          base_url: editingProvider.baseUrl.trim(),
          api_key: editingProvider.apiKey.trim() || undefined,
          enabled_models: editingProvider.enabledModels,
          model_capabilities: editingProvider.modelCapabilities,
          is_active: editingProvider.isActive,
        });
        showToast('已更新模型服务配置', 'success');
      } else {
        await addProvider({
          name: editingProvider.name.trim(),
          protocol: editingProvider.protocol,
          base_url: editingProvider.baseUrl.trim(),
          api_key: editingProvider.apiKey.trim(),
          enabled_models: editingProvider.enabledModels,
          model_capabilities: editingProvider.modelCapabilities,
          is_active: editingProvider.isActive,
        });
        showToast(`已添加模型服务「${editingProvider.name.trim()}」`, 'success');
      }
      setEditingProvider(null);
    } catch (err) {
      setProviderFormError(err instanceof Error ? err.message : '保存模型服务失败');
    } finally {
      setSavingProvider(false);
    }
  };

  const handleDeleteProvider = async (p: ProviderOut) => {
    if (p.is_builtin) return;
    const ok = window.confirm(`确定删除模型服务「${p.name}」吗？`);
    if (!ok) return;
    try {
      await removeProvider(p.id);
      if (editingProvider?.id === p.id) setEditingProvider(null);
      showToast(`已删除「${p.name}」`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const NAV_ITEMS: Array<{ id: SettingsSection; label: string; icon: typeof Palette }> = [
    { id: 'general', label: '常规与外观', icon: Palette },
    { id: 'agent', label: 'Agent 配置', icon: SlidersHorizontal },
    { id: 'memory', label: '记忆', icon: Brain },
    { id: 'providers', label: '模型服务', icon: Cpu },
    { id: 'account', label: '账号与退出', icon: User },
  ];

  return (
    <AccessibleDialog
      data-testid="system-settings-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[3px]"
      aria-labelledby="system-settings-dialog-title"
      onClose={closeSettings}
    >
      <div
        className="optical-popover relative flex h-[600px] max-h-[88vh] w-full max-w-[780px] flex-col overflow-hidden rounded-[20px] sm:flex-row"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Left Navigation Column */}
        <aside
          className="flex min-w-0 shrink-0 flex-col p-2 sm:w-[196px] sm:p-3"
          style={{
            backgroundColor: 'var(--bg-rail)',
            borderRight: '1px solid var(--border-subtle)',
          }}
        >
          <div id="system-settings-dialog-title" className="px-2.5 pb-2 pt-1.5 text-[15px] font-semibold">系统设置</div>
          <nav aria-label="设置分类" className="flex flex-wrap gap-1 sm:block sm:space-y-1">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = settingsSection === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`settings-nav-${item.id}`}
                  aria-current={active ? 'page' : undefined}
                  onClick={() => {
                    setSettingsSection(item.id);
                    setEditingProvider(null);
                  }}
                  className="flex min-h-6 items-center gap-1.5 rounded-[10px] px-2 py-1 text-left text-[12px] transition-colors hover:bg-[var(--hover-wash)] sm:w-full sm:gap-2.5 sm:px-2.5 sm:py-2 sm:text-[13.5px]"
                  style={{
                    backgroundColor: active ? 'var(--bg-active)' : undefined,
                    color: active ? 'var(--fg-primary)' : 'var(--fg-secondary)',
                    fontWeight: active ? 500 : 400,
                  }}
                >
                  <Icon
                    size={16}
                    strokeWidth={1.75}
                    style={{
                      color: active ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
                    }}
                  />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>
        </aside>

        {/* Right Detail Content */}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" style={{ backgroundColor: 'var(--bg-surface)' }}>
          <div
            className="flex h-[52px] shrink-0 items-center justify-between px-4 sm:px-6"
            style={{ borderBottom: '1px solid var(--border-subtle)' }}
          >
            <h2 className="text-[15px] font-semibold">
              {NAV_ITEMS.find((i) => i.id === settingsSection)?.label}
            </h2>
            <button
              type="button"
              onClick={closeSettings}
              className="flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
              aria-label="关闭设置"
            >
              <X size={16} />
            </button>
          </div>

          <div className="rev-scroll min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-6 sm:py-5">
            {/* 1. General & Appearance */}
            {settingsSection === 'general' && (
              <div className="space-y-6">
                <div>
                  <div className="mb-2.5 text-[13.5px] font-medium">界面主题</div>
                  <div className="grid grid-cols-3 gap-3">
                    {(
                      [
                        { id: 'light', label: '浅色模式', desc: '通透纯白与柔光渐变', icon: Sun },
                        { id: 'dark', label: '深色模式', desc: '柔和纯黑极简视觉', icon: Moon },
                        { id: 'system', label: '跟随系统', desc: '自动匹配设备外观', icon: Monitor },
                      ] as const
                    ).map((opt) => {
                      const Icon = opt.icon;
                      const active = themePreference === opt.id;
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          data-testid={`theme-option-${opt.id}`}
                          onClick={() => void handleThemeChange(opt.id)}
                          className="flex flex-col items-start rounded-[14px] p-3.5 text-left transition-all"
                          style={{
                            backgroundColor: active ? 'var(--bg-active)' : 'var(--bg-subtle)',
                            boxShadow: active
                              ? '0 0 0 1.5px var(--accent-cobalt-solid)'
                              : 'none',
                          }}
                        >
                          <Icon
                            size={17}
                            style={{
                              color: active
                                ? 'var(--accent-cobalt-solid)'
                                : 'var(--fg-secondary)',
                            }}
                          />
                          <div className="mt-2.5 text-[13.5px] font-medium">{opt.label}</div>
                          <div className="mt-0.5 text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                            {opt.desc}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div>
                  <div className="mb-2 text-[13.5px] font-medium">界面语言</div>
                  <select
                    value={prefs?.language ?? 'zh-CN'}
                    onChange={(e) => void updateSettings({ language: e.target.value })}
                    className="h-10 w-56 rounded-[10px] px-3 text-[13.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-subtle)' }}
                  >
                    <option value="zh-CN">简体中文</option>
                    <option value="en-US">English</option>
                  </select>
                </div>
              </div>
            )}

            {/* 2. Agent Configuration */}
            {settingsSection === 'agent' && (
              <div className="space-y-5">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-[13.5px] font-medium">默认思考强度</div>
                    <div className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      新建会话时默认采用的推理深度档位
                    </div>
                  </div>
                  <select
                    value={prefs?.default_thinking_effort ?? 'medium'}
                    onChange={(e) =>
                      void updateSettings({
                        default_thinking_effort: e.target.value as ThinkingEffort,
                      })
                    }
                    className="h-9 rounded-[10px] px-3 text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-subtle)' }}
                  >
                    <option value="off">关闭</option>
                    <option value="low">低</option>
                    <option value="medium">中</option>
                    <option value="high">高</option>
                  </select>
                </div>

                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-[13.5px] font-medium">自动批准文件写入</div>
                    <div className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      允许助手直接修改工作区内的代码与文档，无需逐次确认
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={prefs?.auto_approve_writes ?? true}
                    data-checked={prefs?.auto_approve_writes ?? true ? 'true' : 'false'}
                    onClick={() =>
                      void updateSettings({
                        auto_approve_writes: !(prefs?.auto_approve_writes ?? true),
                      })
                    }
                    className="rev-switch"
                  >
                    <span className="rev-switch-thumb" />
                  </button>
                </div>

                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-[13.5px] font-medium">自动批准命令执行</div>
                    <div className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      关闭时，运行脚本或终端命令前将弹出人工审批卡片
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={prefs?.auto_approve_exec ?? false}
                    data-checked={prefs?.auto_approve_exec ?? false ? 'true' : 'false'}
                    onClick={() =>
                      void updateSettings({
                        auto_approve_exec: !(prefs?.auto_approve_exec ?? false),
                      })
                    }
                    className="rev-switch"
                  >
                    <span className="rev-switch-thumb" />
                  </button>
                </div>

                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-[13.5px] font-medium">自动上下文压缩</div>
                    <div className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      对话接近窗口上限时自动提炼历史摘要，保持长程连贯性
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={prefs?.auto_compact ?? true}
                    data-checked={prefs?.auto_compact ?? true ? 'true' : 'false'}
                    onClick={() =>
                      void updateSettings({
                        auto_compact: !(prefs?.auto_compact ?? true),
                      })
                    }
                    className="rev-switch"
                  >
                    <span className="rev-switch-thumb" />
                  </button>
                </div>

                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-[13.5px] font-medium">单轮最大执行步数</div>
                    <div className="text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                      留空表示无限制，由任务自然收敛或外部预算控制
                    </div>
                  </div>
                  <input
                    type="number"
                    min={1}
                    data-testid="settings-max-steps-input"
                    value={maxStepsDraft}
                    placeholder="无限制"
                    onChange={(e) => setMaxStepsDraft(e.target.value)}
                    onBlur={() => void handleCommitMaxSteps()}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void handleCommitMaxSteps();
                    }}
                    className="tabular-nums h-9 w-24 rounded-[10px] px-3 text-right text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-subtle)' }}
                  />
                </div>

                {/* Web Search Providers */}
                <div
                  className="space-y-3 rounded-[14px] p-4"
                  style={{
                    backgroundColor: 'var(--bg-rail)',
                    borderTop: '1px solid var(--border-subtle)',
                  }}
                >
                  <div className="flex items-center justify-between">
                    <div>
                      <div className="text-[13.5px] font-medium">联网搜索引擎</div>
                      <div className="text-[11.5px]" style={{ color: 'var(--fg-muted)' }}>
                        配置个人 SearXNG 或 Bocha / Tavily / Exa 密钥（安全只写存储）
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={savingWebSearch}
                      onClick={() => void handleSaveWebSearch()}
                      className="h-8 rounded-[8px] px-3 text-[12px] font-medium text-white disabled:opacity-50"
                      style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                    >
                      {savingWebSearch ? '保存中…' : '保存搜索配置'}
                    </button>
                  </div>

                  <div className="space-y-2.5">
                    <div className="flex items-center gap-2">
                      <span className="w-20 shrink-0 text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
                        SearXNG
                      </span>
                      <input
                        type="url"
                        value={searxngUrlDraft}
                        onChange={(e) => setSearxngUrlDraft(e.target.value)}
                        placeholder="https://searx.example.com"
                        className="h-8 flex-1 rounded-[8px] px-2.5 font-mono text-[12px] outline-none"
                        style={{ backgroundColor: 'var(--bg-surface)' }}
                      />
                      <button
                        type="button"
                        disabled={probingProvider === 'searxng'}
                        onClick={() => void handleProbeWebSearch('searxng')}
                        className="h-8 shrink-0 rounded-[8px] px-2.5 text-[11.5px] transition-colors hover:bg-[var(--hover-wash-strong)]"
                        style={{ backgroundColor: 'var(--bg-surface)', color: 'var(--fg-secondary)' }}
                      >
                        {probingProvider === 'searxng' ? '测试中…' : '测试'}
                      </button>
                    </div>

                    {(
                      [
                        {
                          id: 'bocha' as const,
                          label: 'Bocha',
                          field: 'bocha_api_key' as const,
                          value: bochaKeyDraft,
                          setValue: setBochaKeyDraft,
                        },
                        {
                          id: 'tavily' as const,
                          label: 'Tavily',
                          field: 'tavily_api_key' as const,
                          value: tavilyKeyDraft,
                          setValue: setTavilyKeyDraft,
                        },
                        {
                          id: 'exa' as const,
                          label: 'Exa',
                          field: 'exa_api_key' as const,
                          value: exaKeyDraft,
                          setValue: setExaKeyDraft,
                        },
                      ] as const
                    ).map((item) => (
                      <div key={item.id} className="flex items-center gap-2">
                        <span className="w-20 shrink-0 text-[12px]" style={{ color: 'var(--fg-secondary)' }}>
                          {item.label}
                        </span>
                        <input
                          type="password"
                          value={item.value}
                          onChange={(e) => item.setValue(e.target.value)}
                          placeholder={`输入 ${item.label} API Key（留空保持不变）`}
                          className="h-8 flex-1 rounded-[8px] px-2.5 font-mono text-[12px] outline-none"
                          style={{ backgroundColor: 'var(--bg-surface)' }}
                        />
                        <button
                          type="button"
                          onClick={() => void handleClearSearchKey(item.field)}
                          className="h-8 shrink-0 rounded-[8px] px-2 text-[11.5px] hover:bg-[var(--hover-wash)]"
                          style={{ color: 'var(--accent-coral-solid)' }}
                        >
                          清除
                        </button>
                        <button
                          type="button"
                          disabled={probingProvider === item.id}
                          onClick={() => void handleProbeWebSearch(item.id)}
                          className="h-8 shrink-0 rounded-[8px] px-2.5 text-[11.5px] transition-colors hover:bg-[var(--hover-wash-strong)]"
                          style={{ backgroundColor: 'var(--bg-surface)', color: 'var(--fg-secondary)' }}
                        >
                          {probingProvider === item.id ? '测试中…' : '测试'}
                        </button>
                      </div>
                    ))}
                  </div>

                  {probeResult && (
                    <div
                      className="flex items-center gap-1.5 text-[12px]"
                      style={{
                        color: probeResult.ok
                          ? 'var(--accent-emerald-solid)'
                          : 'var(--accent-coral-solid)',
                      }}
                    >
                      {probeResult.ok ? <CheckCircle2 size={13} /> : <XCircle size={13} />}
                      <span>{probeResult.message}</span>
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* 3. Model Services (2-step setup, zero jargon, zero pre-filled errors) */}
            {settingsSection === 'memory' && <MemoryPanel key={memory.projectId} memory={memory} />}

            {settingsSection === 'providers' && (
              <div>
                {editingProvider ? (
                  /* Step 2: Provider Detail Configuration */
                  <div data-testid="provider-detail-form" className="space-y-4">
                    <div className="flex items-center justify-between">
                      <button
                        type="button"
                        onClick={() => setEditingProvider(null)}
                        className="inline-flex items-center gap-1.5 rounded-[8px] px-2 py-1 text-[13px] transition-colors hover:bg-[var(--hover-wash)]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        <ArrowLeft size={14} />
                        <span>返回服务商列表</span>
                      </button>
                      <span
                        className="rounded-full px-2.5 py-0.5 text-[11.5px] font-medium"
                        style={{
                          backgroundColor: 'var(--bg-subtle)',
                          color: 'var(--fg-secondary)',
                        }}
                      >
                        {editingProvider.protocol === 'anthropic'
                          ? 'Anthropic 兼容'
                          : 'OpenAI 兼容'}
                      </span>
                    </div>

                    <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                      <div>
                        <label
                          className="mb-1.5 block text-[12.5px]"
                          style={{ color: 'var(--fg-secondary)' }}
                        >
                          服务商名称
                        </label>
                        <input
                          type="text"
                          value={editingProvider.name}
                          onChange={(e) =>
                            setEditingProvider({ ...editingProvider, name: e.target.value })
                          }
                          className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none"
                          style={{ backgroundColor: 'var(--bg-subtle)' }}
                        />
                      </div>

                      <div>
                        <label
                          className="mb-1.5 block text-[12.5px]"
                          style={{ color: 'var(--fg-secondary)' }}
                        >
                          兼容格式
                        </label>
                        <select
                          value={editingProvider.protocol}
                          onChange={(e) =>
                            setEditingProvider({
                              ...editingProvider,
                              protocol: e.target.value as ProviderProtocol,
                            })
                          }
                          className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none"
                          style={{ backgroundColor: 'var(--bg-subtle)' }}
                        >
                          <option value="openai">OpenAI 兼容</option>
                          <option value="anthropic">Anthropic 兼容</option>
                        </select>
                      </div>
                    </div>

                    <div>
                      <label
                        className="mb-1.5 block text-[12.5px]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        API 地址
                      </label>
                      <input
                        type="url"
                        value={editingProvider.baseUrl}
                        onChange={(e) =>
                          setEditingProvider({ ...editingProvider, baseUrl: e.target.value })
                        }
                        placeholder={
                          editingProvider.protocol === 'anthropic'
                            ? 'https://api.anthropic.com'
                            : 'https://api.openai.com/v1'
                        }
                        className="h-10 w-full rounded-[10px] px-3 font-mono text-[13px] outline-none"
                        style={{ backgroundColor: 'var(--bg-subtle)' }}
                      />
                      <div
                        className="mt-1 truncate font-mono text-[11.5px]"
                        style={{ color: 'var(--fg-muted)' }}
                      >
                        请求预览：{buildEndpointPreview(editingProvider.baseUrl, editingProvider.protocol)}
                      </div>
                    </div>

                    <div>
                      <label
                        className="mb-1.5 block text-[12.5px]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        API Key
                      </label>
                      <div className="relative">
                        <input
                          type={showKey ? 'text' : 'password'}
                          value={editingProvider.apiKey}
                          onChange={(e) =>
                            setEditingProvider({ ...editingProvider, apiKey: e.target.value })
                          }
                          placeholder={
                            editingProvider.maskedKey
                              ? `已配置 (${editingProvider.maskedKey})，留空则保持不变`
                              : '请输入 API Key'
                          }
                          className="h-10 w-full rounded-[10px] pl-3 pr-10 font-mono text-[13px] outline-none"
                          style={{ backgroundColor: 'var(--bg-subtle)' }}
                        />
                        <button
                          type="button"
                          onClick={() => setShowKey((v) => !v)}
                          className="absolute right-2.5 top-2.5 rounded p-1 hover:bg-[var(--hover-wash)]"
                          style={{ color: 'var(--fg-muted)' }}
                          aria-label={showKey ? '隐藏密钥' : '显示密钥'}
                        >
                          {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
                        </button>
                      </div>
                    </div>

                    {/* Models Discovery & Selection */}
                    <div
                      className="space-y-3 rounded-[14px] p-4"
                      style={{ backgroundColor: 'var(--bg-rail)' }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[13px] font-medium">可用模型列表</span>
                        <button
                          type="button"
                          disabled={discovering}
                          onClick={() => void handleDiscoverModels()}
                          className="inline-flex h-8 items-center gap-1.5 rounded-[8px] px-3 text-[12px] font-medium transition-colors hover:opacity-90 disabled:opacity-50"
                          style={{
                            backgroundColor: 'var(--accent-cobalt-soft)',
                            color: 'var(--accent-cobalt-solid)',
                          }}
                        >
                          {discovering ? (
                            <Loader2 size={13} className="animate-rev-spin" />
                          ) : (
                            <RefreshCw size={13} />
                          )}
                          <span>拉取模型 / 测试连接</span>
                        </button>
                      </div>

                      {discoverStatus && (
                        <div
                          className="flex items-center gap-1.5 text-[12px]"
                          style={{
                            color: discoverStatus.ok
                              ? 'var(--accent-emerald-solid)'
                              : 'var(--accent-coral-solid)',
                          }}
                        >
                          {discoverStatus.ok ? (
                            <CheckCircle2 size={14} />
                          ) : (
                            <XCircle size={14} />
                          )}
                          <span>{discoverStatus.message}</span>
                        </div>
                      )}

                      {/* Selected Enabled Model Chips */}
                      {editingProvider.enabledModels.length > 0 && (
                        <div className="space-y-2">
                          <div className="flex flex-wrap gap-1.5">
                            {editingProvider.enabledModels.map((m) => (
                              <span
                                key={m}
                                className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-mono text-[11.5px]"
                                style={{
                                  backgroundColor: 'var(--bg-surface)',
                                  color: 'var(--fg-primary)',
                                  boxShadow: 'var(--shadow-card)',
                                }}
                              >
                                <span>{m}</span>
                                <button
                                  type="button"
                                  onClick={() => toggleModelEnabled(m)}
                                  className="rounded-full p-0.5 hover:bg-[var(--hover-wash)]"
                                  style={{ color: 'var(--fg-muted)' }}
                                >
                                  <X size={11} />
                                </button>
                              </span>
                            ))}
                          </div>

                          {/* Optional per-model capability overrides (context_window / soft compact / max output) */}
                          <details className="rounded-[10px] px-3 py-2" style={{ backgroundColor: 'var(--bg-surface)' }}>
                            <summary
                              className="cursor-pointer select-none text-[11.5px] font-medium"
                              style={{ color: 'var(--fg-secondary)' }}
                            >
                              高级：自定义模型上下文窗口与压缩阈值（可选）
                            </summary>
                            <div className="mt-2.5 space-y-2">
                              {editingProvider.enabledModels.map((m) => {
                                const cap = editingProvider.modelCapabilities[m] ?? {};
                                return (
                                  <div
                                    key={m}
                                    className="grid grid-cols-1 gap-1.5 rounded-[8px] p-2 sm:grid-cols-4 sm:items-center"
                                    style={{ backgroundColor: 'var(--bg-rail)' }}
                                  >
                                    <span className="truncate font-mono text-[11.5px]" title={m}>
                                      {m}
                                    </span>
                                    <input
                                      type="number"
                                      min={1024}
                                      placeholder="上下文窗口 (如 1000000)"
                                      value={cap.context_window ?? ''}
                                      onChange={(e) =>
                                        updateModelCapability(m, 'context_window', e.target.value)
                                      }
                                      className="tabular-nums h-7 rounded-[6px] px-2 text-[11.5px] outline-none"
                                      style={{ backgroundColor: 'var(--bg-surface)' }}
                                    />
                                    <input
                                      type="number"
                                      min={1024}
                                      placeholder="软压缩阈值 (如 256000)"
                                      value={cap.auto_compact_soft_tokens ?? ''}
                                      onChange={(e) =>
                                        updateModelCapability(
                                          m,
                                          'auto_compact_soft_tokens',
                                          e.target.value,
                                        )
                                      }
                                      className="tabular-nums h-7 rounded-[6px] px-2 text-[11.5px] outline-none"
                                      style={{ backgroundColor: 'var(--bg-surface)' }}
                                    />
                                    <input
                                      type="number"
                                      min={256}
                                      placeholder="最大输出 (如 32768)"
                                      value={cap.max_output_tokens ?? ''}
                                      onChange={(e) =>
                                        updateModelCapability(m, 'max_output_tokens', e.target.value)
                                      }
                                      className="tabular-nums h-7 rounded-[6px] px-2 text-[11.5px] outline-none"
                                      style={{ backgroundColor: 'var(--bg-surface)' }}
                                    />
                                  </div>
                                );
                              })}
                            </div>
                          </details>
                        </div>
                      )}

                      {/* Manual Add Model ID */}
                      <div className="flex gap-2">
                        <input
                          type="text"
                          value={manualModelInput}
                          onChange={(e) => setManualModelInput(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              addManualModel();
                            }
                          }}
                          placeholder="手动添加模型 ID（回车加入）"
                          className="h-9 flex-1 rounded-[9px] px-3 font-mono text-[12.5px] outline-none"
                          style={{ backgroundColor: 'var(--bg-surface)' }}
                        />
                        <button
                          type="button"
                          onClick={addManualModel}
                          className="h-9 rounded-[9px] px-3 text-[12.5px] font-medium transition-colors hover:bg-[var(--hover-wash-strong)]"
                          style={{
                            backgroundColor: 'var(--bg-surface)',
                            color: 'var(--fg-secondary)',
                          }}
                        >
                          添加
                        </button>
                      </div>

                      {/* Searchable Remote Model Picker */}
                      {discoveredModels.length > 0 && (
                        <div className="space-y-2 pt-1">
                          <div className="relative">
                            <Search
                              size={13}
                              className="absolute left-2.5 top-2.5"
                              style={{ color: 'var(--fg-muted)' }}
                            />
                            <input
                              type="text"
                              value={modelSearch}
                              onChange={(e) => setModelSearch(e.target.value)}
                              placeholder="搜索拉取到的模型…"
                              className="h-8 w-full rounded-[8px] pl-8 pr-3 text-[12px] outline-none"
                              style={{ backgroundColor: 'var(--bg-surface)' }}
                            />
                          </div>
                          <div className="rev-scroll max-h-[140px] space-y-0.5 overflow-y-auto">
                            {filteredDiscovered.map((item) => {
                              const checked = editingProvider.enabledModels.includes(item.id);
                              return (
                                <button
                                  key={item.id}
                                  type="button"
                                  onClick={() => toggleModelEnabled(item.id)}
                                  className="flex w-full items-center justify-between rounded-[8px] px-2.5 py-1.5 text-left font-mono text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
                                >
                                  <span className="truncate">{item.id}</span>
                                  {checked && (
                                    <Check
                                      size={14}
                                      style={{ color: 'var(--accent-cobalt-solid)' }}
                                    />
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}
                    </div>

                    {providerFormError && (
                      <div className="text-[12.5px]" style={{ color: 'var(--accent-coral-solid)' }}>
                        {providerFormError}
                      </div>
                    )}

                    <div className="flex justify-end gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => setEditingProvider(null)}
                        className="h-9 rounded-[10px] px-4 text-[13px] hover:bg-[var(--hover-wash)]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        disabled={savingProvider}
                        onClick={() => void handleSaveProvider()}
                        className="h-9 rounded-[10px] px-5 text-[13px] font-medium text-white disabled:opacity-50"
                        style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                      >
                        {savingProvider ? '保存中…' : '保存配置'}
                      </button>
                    </div>
                  </div>
                ) : (
                  /* Provider List View */
                  <div className="space-y-4">
                    <div className="flex items-center justify-between">
                      <p className="text-[13px]" style={{ color: 'var(--fg-muted)' }}>
                        管理默认内置模型与自定义 OpenAI / Anthropic 兼容服务
                      </p>
                      <button
                        type="button"
                        data-testid="add-provider-btn"
                        onClick={openStepOneAdd}
                        className="inline-flex h-9 items-center gap-1.5 rounded-[10px] px-3.5 text-[13px] font-medium text-white transition-opacity hover:opacity-95"
                        style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                      >
                        <Plus size={15} />
                        <span>添加模型服务</span>
                      </button>
                    </div>

                    <div className="space-y-2.5">
                      {providers.map((p) => (
                        <div
                          key={p.id}
                          className="flex items-center justify-between gap-3 rounded-[14px] p-4 transition-colors"
                          style={{ backgroundColor: 'var(--bg-rail)' }}
                        >
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <span className="truncate text-[14px] font-medium">{p.name}</span>
                              <span
                                className="rounded-full px-2 py-0.5 text-[11px]"
                                style={{
                                  backgroundColor: 'var(--bg-surface)',
                                  color: 'var(--fg-muted)',
                                }}
                              >
                                {p.protocol === 'anthropic' ? 'Anthropic 兼容' : 'OpenAI 兼容'}
                              </span>
                              {p.is_builtin && (
                                <span
                                  className="rounded-full px-2 py-0.5 text-[11px]"
                                  style={{
                                    backgroundColor: 'var(--accent-cobalt-soft)',
                                    color: 'var(--accent-cobalt-solid)',
                                  }}
                                >
                                  内置
                                </span>
                              )}
                            </div>
                            <div
                              className="mt-1 truncate text-[12px]"
                              style={{ color: 'var(--fg-muted)' }}
                            >
                              {p.enabled_models.length > 0
                                ? `已启用 ${p.enabled_models.length} 个模型：${p.enabled_models.slice(0, 3).join('、')}`
                                : p.base_url || '默认体验服务'}
                            </div>
                          </div>

                          {!p.is_builtin && (
                            <div className="flex shrink-0 items-center gap-2">
                              <button
                                type="button"
                                onClick={() => openExistingProvider(p)}
                                className="h-8 rounded-[8px] px-3 text-[12.5px] transition-colors hover:bg-[var(--hover-wash-strong)]"
                                style={{
                                  backgroundColor: 'var(--bg-surface)',
                                  color: 'var(--fg-secondary)',
                                }}
                              >
                                配置
                              </button>
                              <button
                                type="button"
                                role="switch"
                                aria-checked={p.is_active}
                                data-checked={p.is_active ? 'true' : 'false'}
                                onClick={() =>
                                  void patchProvider(p.id, { is_active: !p.is_active })
                                }
                                className="rev-switch"
                              >
                                <span className="rev-switch-thumb" />
                              </button>
                              <button
                                type="button"
                                onClick={() => void handleDeleteProvider(p)}
                                className="flex h-8 w-8 items-center justify-center rounded-[8px] hover:bg-[var(--hover-wash)]"
                                style={{ color: 'var(--accent-coral-solid)' }}
                                aria-label={`删除 ${p.name}`}
                              >
                                <Trash2 size={14} />
                              </button>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* 4. Account & Logout */}
            {settingsSection === 'account' && (
              <div className="space-y-6">
                <form onSubmit={handleSaveProfile} className="space-y-4">
                  <div className="flex items-center gap-4">
                    <UserAvatar
                      name={displayName || user?.username || 'User'}
                      avatarUrl={avatarUrl || user?.avatar_url}
                      size={56}
                    />
                    <div className="min-w-0">
                      <div className="truncate text-[15px] font-semibold">
                        {user?.display_name || user?.username}
                      </div>
                      <div className="truncate text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
                        {user?.email}
                      </div>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                    <div>
                      <label
                        className="mb-1.5 block text-[12.5px]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        显示名称
                      </label>
                      <input
                        type="text"
                        value={displayName}
                        onChange={(e) => setDisplayName(e.target.value)}
                        className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none"
                        style={{ backgroundColor: 'var(--bg-subtle)' }}
                      />
                    </div>
                    <div>
                      <label
                        className="mb-1.5 block text-[12.5px]"
                        style={{ color: 'var(--fg-secondary)' }}
                      >
                        头像图片链接（可选）
                      </label>
                      <input
                        type="url"
                        value={avatarUrl}
                        onChange={(e) => setAvatarUrl(e.target.value)}
                        placeholder="留空则使用默认头像"
                        className="h-10 w-full rounded-[10px] px-3 text-[13px] outline-none"
                        style={{ backgroundColor: 'var(--bg-subtle)' }}
                      />
                    </div>
                  </div>

                  <div>
                    <button
                      type="submit"
                      disabled={savingProfile}
                      className="h-9 rounded-[10px] px-4 text-[13px] font-medium text-white disabled:opacity-50"
                      style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                    >
                      {savingProfile ? '保存中…' : '保存资料'}
                    </button>
                  </div>
                </form>

                {quota && (
                  <div
                    className="rounded-[14px] p-4"
                    style={{ backgroundColor: 'var(--bg-rail)' }}
                  >
                    <div className="mb-1 text-[13px] font-medium">体验配额</div>
                    <div className="tabular-nums text-[13px]" style={{ color: 'var(--fg-secondary)' }}>
                      已使用 ${quota.quota_usd_used.toFixed(4)} / 总额度 ${quota.quota_usd_limit.toFixed(2)}
                    </div>
                  </div>
                )}

                <div
                  className="pt-4"
                  style={{ borderTop: '1px solid var(--border-subtle)' }}
                >
                  <button
                    type="button"
                    data-testid="settings-logout-btn"
                    onClick={() => void handleLogout()}
                    className="inline-flex h-9 items-center gap-2 rounded-[10px] px-4 text-[13px] font-medium transition-colors hover:opacity-90"
                    style={{
                      backgroundColor: 'var(--accent-coral-soft)',
                      color: 'var(--accent-coral-solid)',
                    }}
                  >
                    <LogOut size={15} />
                    <span>退出登录</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Step 1 Lightweight Sub-Dialog: Add Model Service (Name + Protocol) */}
        {addStepOneOpen && (
          <AccessibleDialog
            data-testid="add-provider-step1-dialog"
            className="absolute inset-0 z-20 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
            aria-labelledby="add-provider-dialog-title"
            onClose={() => setAddStepOneOpen(false)}
          >
            <form
              onSubmit={proceedToProviderDetail}
              className="optical-popover w-full max-w-[380px] space-y-4 rounded-[18px] p-5"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between">
                <h3 id="add-provider-dialog-title" className="text-[15px] font-semibold">添加模型服务</h3>
                <button
                  type="button"
                  onClick={() => setAddStepOneOpen(false)}
                  aria-label="关闭添加模型服务"
                  className="flex h-7 w-7 items-center justify-center rounded-lg hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--fg-muted)' }}
                >
                  <X size={15} />
                </button>
              </div>

              <div>
                <label
                  className="mb-1.5 block text-[12.5px]"
                  style={{ color: 'var(--fg-secondary)' }}
                >
                  服务商名称
                </label>
                <input
                  type="text"
                  data-dialog-focus
                  aria-label="服务商名称"
                  value={newProviderName}
                  onChange={(e) => setNewProviderName(e.target.value)}
                  placeholder="例如：DeepSeek、OpenAI、Claude"
                  className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>

              <div>
                <label
                  className="mb-1.5 block text-[12.5px]"
                  style={{ color: 'var(--fg-secondary)' }}
                >
                  兼容格式
                </label>
                <div className="grid grid-cols-2 gap-2.5">
                  {(
                    [
                      { id: 'openai', label: 'OpenAI 兼容' },
                      { id: 'anthropic', label: 'Anthropic 兼容' },
                    ] as const
                  ).map((opt) => {
                    const active = newProviderProtocol === opt.id;
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setNewProviderProtocol(opt.id)}
                        className="h-10 rounded-[10px] text-[13px] font-medium transition-all"
                        style={{
                          backgroundColor: active ? 'var(--bg-active)' : 'var(--bg-subtle)',
                          color: active ? 'var(--accent-cobalt-solid)' : 'var(--fg-secondary)',
                          boxShadow: active
                            ? '0 0 0 1.5px var(--accent-cobalt-solid)'
                            : 'none',
                        }}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setAddStepOneOpen(false)}
                  className="h-9 rounded-[10px] px-3.5 text-[13px] hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--fg-secondary)' }}
                >
                  取消
                </button>
                <button
                  type="submit"
                  data-testid="add-provider-next-btn"
                  className="h-9 rounded-[10px] px-4 text-[13px] font-medium text-white"
                  style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
                >
                  下一步
                </button>
              </div>
            </form>
          </AccessibleDialog>
        )}
      </div>
    </AccessibleDialog>
  );
}
