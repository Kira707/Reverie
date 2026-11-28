import { AlertCircle, Check, RotateCcw, SlidersHorizontal } from 'lucide-react';
import { inferModelProfile, resolveModelParamWarnings } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ReasoningEffort } from '@/types/ui';

interface ModelParamsPopoverProps {
  displayModel: string;
  onClose: () => void;
}

const EFFORT_OPTIONS: Array<{ value: ReasoningEffort; label: string }> = [
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Med' },
  { value: 'high', label: 'High' },
];

export function ModelParamsPopover({ displayModel, onClose }: ModelParamsPopoverProps) {
  const { apiKeys } = useAuthStore();
  const {
    selectedApiKeyId,
    setSelectedApiKeyId,
    modelOverrides,
    setModelOverrides,
    resetModelOverrides,
    reasoningEffort,
    setReasoningEffort,
  } = useSessionStore();
  const { setByokModalOpen } = useUiStore();

  const profile = inferModelProfile(displayModel);
  const warnings = resolveModelParamWarnings(
    displayModel,
    modelOverrides,
    profile.supportsReasoning ? reasoningEffort : undefined,
  );

  return (
    <div className="optical-popover absolute right-0 top-[34px] z-40 w-[300px] rounded-[12px] p-3">
      <div className="mb-2 flex items-center justify-between">
        <span className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
          <SlidersHorizontal size={12} style={{ color: 'var(--mode-accent)' }} />
          <span>模型路由与参数</span>
        </span>
        {(modelOverrides.temperature !== undefined || modelOverrides.max_tokens !== undefined) && (
          <button
            type="button"
            onClick={resetModelOverrides}
            className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            <RotateCcw size={10} />
            <span>重置</span>
          </button>
        )}
      </div>

      {/* Key Selector */}
      <div className="mb-3 space-y-1">
        <div className="text-[11px]" style={{ color: 'var(--fg-muted)' }}>
          模型密钥路由
        </div>
        <button
          type="button"
          onClick={() => setSelectedApiKeyId(null)}
          className="flex w-full items-center justify-between rounded-[6px] px-2 py-1.5 text-left text-[12px] hover:bg-[var(--hover-wash)]"
          style={{
            backgroundColor: selectedApiKeyId === null ? 'var(--bg-tonal-4)' : 'var(--bg-tonal-0)',
            color: 'var(--fg-primary)',
          }}
        >
          <span>自动解析（优先激活 BYOK）</span>
          {selectedApiKeyId === null && <Check size={12} style={{ color: 'var(--mode-accent)' }} />}
        </button>

        {apiKeys.map((k) => {
          const active = selectedApiKeyId === k.id;
          return (
            <button
              key={k.id}
              type="button"
              onClick={() => setSelectedApiKeyId(k.id)}
              className="flex w-full items-center justify-between gap-2 rounded-[6px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
              style={{
                backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
              }}
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-[12px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                  {k.label}
                </div>
                <div className="truncate font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
                  {k.default_model} · {k.masked_key}
                </div>
              </div>
              {active && <Check size={12} style={{ color: 'var(--mode-accent)' }} />}
            </button>
          );
        })}
      </div>

      {/* Sampling Parameters */}
      <div
        className="space-y-2.5 pt-2.5"
        style={{ borderTop: '1px solid var(--border-subtle)' }}
      >
        {/* Temperature */}
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11.5px]">
            <label style={{ color: 'var(--fg-secondary)' }}>Temperature</label>
            <span className="tabular-nums font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
              {modelOverrides.temperature !== undefined
                ? modelOverrides.temperature.toFixed(2)
                : '默认'}
            </span>
          </div>
          <input
            type="range"
            min={0}
            max={1.5}
            step={0.05}
            value={modelOverrides.temperature ?? 0.7}
            onChange={(e) =>
              setModelOverrides({ temperature: Number.parseFloat(e.target.value) })
            }
            className="w-full accent-[var(--mode-accent)]"
          />
        </div>

        {/* Max Tokens */}
        <div className="flex items-center justify-between gap-2 text-[11.5px]">
          <label style={{ color: 'var(--fg-secondary)' }}>Max Output Tokens</label>
          <input
            type="number"
            min={256}
            max={profile.maxOutputTokens}
            step={256}
            placeholder={String(profile.maxOutputTokens)}
            value={modelOverrides.max_tokens ?? ''}
            onChange={(e) => {
              const raw = e.target.value.trim();
              setModelOverrides({
                max_tokens: raw ? Math.max(256, Number.parseInt(raw, 10) || 2048) : undefined,
              });
            }}
            className="tabular-nums h-7 w-24 rounded-[6px] px-2 text-right font-mono text-[11.5px] outline-none"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-card)',
            }}
          />
        </div>

        {/* Reasoning Effort */}
        {profile.supportsReasoning && (
          <div className="flex items-center justify-between gap-2 text-[11.5px]">
            <span style={{ color: 'var(--fg-secondary)' }}>推理档位</span>
            <div
              className="flex items-center rounded-full p-0.5 text-[11px]"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-subtle)',
              }}
            >
              {EFFORT_OPTIONS.map((opt) => {
                const active = reasoningEffort === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => setReasoningEffort(opt.value)}
                    className="rounded-full px-2 py-0.5 font-medium"
                    style={{
                      backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                      color: active ? 'var(--accent-iris-solid)' : 'var(--fg-muted)',
                    }}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* ParameterResolver Sanitization Warnings */}
      {warnings.length > 0 && (
        <div
          className="mt-2.5 space-y-1 rounded-[8px] p-2 text-[11px]"
          style={{
            backgroundColor: 'var(--accent-amber-soft)',
            border: '1px solid var(--accent-amber-border)',
            color: 'var(--accent-amber-solid)',
          }}
        >
          <div className="flex items-center gap-1 font-semibold">
            <AlertCircle size={12} />
            <span>ParameterResolver 自动适配提示</span>
          </div>
          {warnings.map((w) => (
            <div key={w.param} style={{ color: 'var(--fg-secondary)' }}>
              • {w.detail}
            </div>
          ))}
        </div>
      )}

      <div className="mt-2.5 pt-2" style={{ borderTop: '1px solid var(--border-subtle)' }}>
        <button
          type="button"
          onClick={() => {
            onClose();
            setByokModalOpen(true);
          }}
          className="w-full rounded-[6px] px-2 py-1.5 text-left text-[12px] font-medium hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--accent-cobalt-solid)' }}
        >
          管理 BYOK 密钥…
        </button>
      </div>
    </div>
  );
}
