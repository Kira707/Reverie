import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  RefreshCw,
  Settings2,
  Sparkles,
} from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ThinkingEffort } from '@/types/api';

const EFFORT_STEPS: Array<{ value: ThinkingEffort; label: string; short: string }> = [
  { value: 'off', label: '关闭', short: '' },
  { value: 'low', label: '低', short: 'Low' },
  { value: 'medium', label: '中', short: 'Med' },
  { value: 'high', label: '高', short: 'High' },
];

function modelSupportsThinking(modelId: string): boolean {
  const lower = modelId.toLowerCase();
  if (!lower) return true;
  if (lower.includes('gpt-3.5') || lower.includes('gpt-4o-mini')) return false;
  return true;
}

function formatModelDisplayName(modelId: string): string {
  if (!modelId) return '默认体验模型';
  return modelId
    .replace(/^deepseek-v([\d.]+)-flash$/i, 'Deepseek V$1 Flash')
    .replace(/^deepseek-r1$/i, 'DeepSeek R1')
    .replace(/^claude-3-7-sonnet.*/i, 'Claude 3.7 Sonnet');
}

/**
 * Compact Model Selector Pill + Upward Popover aligned with Reference Image 2:
 * - Grouped providers (built-in experience models + custom providers)
 * - Manual refresh/pull models button
 * - Discrete thinking effort slider (关闭 / 低 / 中 / 高) synced live with pill tag
 * - Bottom shortcut to Settings -> 模型服务
 */
export function ModelSelectorPopover() {
  const { providers, loadingProviders, refreshProviders } = useAuthStore();
  const {
    selectedProviderId,
    selectedModelId,
    thinkingEffort,
    setSelectedModel,
    setThinkingEffort,
  } = useSessionStore();
  const { openSettings, showToast } = useUiStore();

  const [open, setOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('mousedown', onDocClick);
    return () => window.removeEventListener('mousedown', onDocClick);
  }, []);

  const activeProvider = useMemo(
    () =>
      providers.find((p) => p.id === selectedProviderId) ??
      providers.find((p) => p.is_builtin) ??
      providers[0] ??
      null,
    [providers, selectedProviderId],
  );

  const effectiveModelId =
    selectedModelId || activeProvider?.enabled_models[0] || 'deepseek-v4.1-flash';
  const supportsThinking = modelSupportsThinking(effectiveModelId);
  const activeEffortMeta =
    EFFORT_STEPS.find((s) => s.value === thinkingEffort) ?? EFFORT_STEPS[2]!;
  const effortIndex = Math.max(
    0,
    EFFORT_STEPS.findIndex((s) => s.value === thinkingEffort),
  );

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await refreshProviders();
      showToast('已刷新可用模型列表', 'info');
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <div ref={rootRef} className="relative">
      {/* Model Pill Button (Reference Image 2) */}
      <button
        type="button"
        data-testid="model-selector-pill"
        onClick={() => setOpen((v) => !v)}
        className="flex h-[32px] items-center gap-2 rounded-full px-3 text-[13px] transition-colors"
        style={{
          backgroundColor: 'var(--pill-bg)',
          color: 'var(--fg-primary)',
        }}
        onMouseEnter={(e) => {
          e.currentTarget.style.backgroundColor = 'var(--pill-bg-hover)';
        }}
        onMouseLeave={(e) => {
          e.currentTarget.style.backgroundColor = 'var(--pill-bg)';
        }}
      >
        <span
          className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full"
          style={{
            background: 'linear-gradient(135deg, #4F7BFF 0%, #8A6DF2 100%)',
            color: '#FFFFFF',
          }}
        >
          <Sparkles size={10} />
        </span>

        <span className="max-w-[170px] truncate font-medium">
          {formatModelDisplayName(effectiveModelId)}
        </span>

        {supportsThinking && activeEffortMeta.short && (
          <span
            data-testid="model-thinking-badge"
            className="shrink-0 text-[12.5px] font-medium text-[var(--fg-iris)]"
          >
            {activeEffortMeta.short}
          </span>
        )}

        <ChevronDown size={13} style={{ color: 'var(--fg-muted)' }} />
      </button>

      {/* Upward Popover */}
      {open && (
        <div
          data-testid="model-selector-popover"
          className="optical-popover absolute bottom-10 left-0 z-40 w-[320px] overflow-hidden rounded-[16px]"
        >
          {/* Header */}
          <div
            className="flex items-center justify-between px-3.5 py-2.5"
            style={{ borderBottom: '1px solid var(--border-subtle)' }}
          >
            <span className="text-[12.5px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
              选择模型
            </span>
            <button
              type="button"
              onClick={() => void handleRefresh()}
              disabled={refreshing || loadingProviders}
              title="刷新服务商与模型列表"
              className="flex items-center gap-1 rounded-[7px] px-2 py-1 text-[11.5px] transition-colors hover:bg-[var(--hover-wash)] disabled:opacity-50"
              style={{ color: 'var(--fg-muted)' }}
            >
              <RefreshCw
                size={12}
                className={refreshing || loadingProviders ? 'animate-rev-spin' : ''}
              />
              <span>刷新模型</span>
            </button>
          </div>

          {/* Grouped Provider Model List */}
          <div className="rev-scroll max-h-[240px] space-y-2.5 overflow-y-auto p-2">
            {providers.length === 0 ? (
              <div className="py-5 text-center text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
                暂无可用模型，请前往模型服务配置
              </div>
            ) : (
              providers
                .filter((p) => p.is_active)
                .map((provider) => {
                  const models =
                    provider.enabled_models.length > 0
                      ? provider.enabled_models
                      : provider.is_builtin
                        ? ['deepseek-v4.1-flash']
                        : [];
                  return (
                    <div key={provider.id}>
                      <div className="flex items-center justify-between px-2 pb-1 text-[11px]">
                        <span className="font-medium" style={{ color: 'var(--fg-muted)' }}>
                          {provider.name}
                        </span>
                        <span
                          className="rounded-full px-1.5 py-0.5 text-[10px]"
                          style={{
                            backgroundColor: 'var(--bg-subtle)',
                            color: 'var(--fg-muted)',
                          }}
                        >
                          {provider.protocol === 'anthropic' ? 'Anthropic' : 'OpenAI'}
                        </span>
                      </div>

                      {models.length === 0 ? (
                        <div
                          className="px-2 py-1 text-[12px]"
                          style={{ color: 'var(--fg-placeholder)' }}
                        >
                          尚未勾选启用模型
                        </div>
                      ) : (
                        <div className="space-y-0.5">
                          {models.map((modelId) => {
                            const selected =
                              provider.id === (activeProvider?.id ?? 'platform') &&
                              modelId === effectiveModelId;
                            return (
                              <button
                                key={`${provider.id}:${modelId}`}
                                type="button"
                                onClick={() => {
                                  setSelectedModel(provider.id, modelId);
                                  setOpen(false);
                                }}
                                className="flex w-full items-center justify-between gap-2 rounded-[9px] px-2.5 py-1.5 text-left text-[13px] transition-colors"
                                style={{
                                  backgroundColor: selected ? 'var(--bg-active)' : 'transparent',
                                  color: 'var(--fg-primary)',
                                }}
                                onMouseEnter={(e) => {
                                  if (!selected) {
                                    e.currentTarget.style.backgroundColor = 'var(--hover-wash)';
                                  }
                                }}
                                onMouseLeave={(e) => {
                                  if (!selected) {
                                    e.currentTarget.style.backgroundColor = 'transparent';
                                  }
                                }}
                              >
                                <span className="truncate font-medium">
                                  {formatModelDisplayName(modelId)}
                                </span>
                                {selected && (
                                  <Check
                                    size={14}
                                    className="shrink-0"
                                    style={{ color: 'var(--accent-cobalt-solid)' }}
                                  />
                                )}
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })
            )}
          </div>

          {/* Thinking Effort Discrete Slider */}
          <div
            className="px-3.5 py-3"
            style={{ borderTop: '1px solid var(--border-subtle)' }}
          >
            <div className="mb-2 flex items-center justify-between text-[12px]">
              <span style={{ color: 'var(--fg-secondary)' }}>思考强度</span>
              <span
                className="font-medium"
                style={{
                  color: supportsThinking
                    ? 'var(--accent-iris-solid)'
                    : 'var(--fg-placeholder)',
                }}
              >
                {supportsThinking ? activeEffortMeta.label : '当前模型不支持'}
              </span>
            </div>

            <div className={supportsThinking ? '' : 'pointer-events-none opacity-45'}>
              <input
                type="range"
                data-testid="thinking-effort-slider"
                min={0}
                max={3}
                step={1}
                disabled={!supportsThinking}
                value={effortIndex}
                onChange={(e) => {
                  const idx = Number.parseInt(e.target.value, 10);
                  const step = EFFORT_STEPS[idx];
                  if (step) setThinkingEffort(step.value);
                }}
                className="h-1.5 w-full cursor-pointer appearance-none rounded-full outline-none"
                style={{
                  backgroundColor: 'var(--control-track-off)',
                  accentColor: 'var(--accent-cobalt-solid)',
                }}
              />
              <div className="mt-1.5 flex justify-between text-[11px]">
                {EFFORT_STEPS.map((step) => {
                  const active = thinkingEffort === step.value;
                  return (
                    <button
                      key={step.value}
                      type="button"
                      disabled={!supportsThinking}
                      onClick={() => setThinkingEffort(step.value)}
                      className="rounded px-1.5 py-0.5 transition-colors"
                      style={{
                        color: active ? 'var(--accent-cobalt-solid)' : 'var(--fg-muted)',
                        fontWeight: active ? 600 : 400,
                      }}
                    >
                      {step.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Shortcut to Settings -> 模型服务 */}
          <div
            className="p-1.5"
            style={{ borderTop: '1px solid var(--border-subtle)' }}
          >
            <button
              type="button"
              data-testid="open-model-services-shortcut"
              onClick={() => {
                rootRef.current?.querySelector('button')?.focus();
                setOpen(false);
                openSettings('providers');
              }}
              className="flex w-full items-center justify-between rounded-[9px] px-2.5 py-2 text-[12.5px] transition-colors hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
            >
              <span className="flex items-center gap-2">
                <Settings2 size={14} style={{ color: 'var(--fg-muted)' }} />
                <span>配置模型服务与自定义接口</span>
              </span>
              <ChevronRight size={14} style={{ color: 'var(--fg-muted)' }} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
