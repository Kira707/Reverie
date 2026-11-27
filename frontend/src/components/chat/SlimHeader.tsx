import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ChevronDown,
  Cpu,
  GitBranch,
  Moon,
  PanelLeft,
  PanelRight,
  Sun,
} from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ExecutionMode, SessionDetailOut } from '@/types/api';

interface SlimHeaderProps {
  session: SessionDetailOut | null;
  activeModel: string;
  onSelectParentSession: (parentId: string) => void;
}

const MODE_META: Record<ExecutionMode, { label: string; colorVar: string }> = {
  standard: { label: 'Standard', colorVar: 'var(--accent-cobalt-solid)' },
  plan: { label: 'Plan', colorVar: 'var(--accent-iris-solid)' },
  goal: { label: 'Goal', colorVar: 'var(--accent-amber-solid)' },
};

export function SlimHeader({ session, activeModel, onSelectParentSession }: SlimHeaderProps) {
  const {
    theme,
    toggleTheme,
    mode,
    setMode,
    leftOpen,
    toggleLeft,
    rightOpen,
    toggleRight,
    inspectorPulse,
    setByokModalOpen,
  } = useUiStore();
  const { apiKeys } = useAuthStore();
  const { selectedApiKeyId, setSelectedApiKeyId, isStreaming } = useSessionStore();

  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const modelMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!modelMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (modelMenuRef.current && !modelMenuRef.current.contains(e.target as Node)) {
        setModelMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [modelMenuOpen]);

  const activeByok =
    apiKeys.find((k) => k.id === selectedApiKeyId) ?? apiKeys.find((k) => k.is_active) ?? null;
  const displayModel = activeModel || activeByok?.default_model || 'platform-default';

  return (
    <header
      className="relative z-20 flex h-[48px] shrink-0 items-center justify-between gap-3 px-3"
      style={{
        backgroundColor: 'var(--bg-tonal-2)',
        borderBottom: '1px solid var(--border-subtle)',
      }}
    >
      {/* Left: Sidebar Toggle + Session Title / Breadcrumb */}
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <button
          type="button"
          onClick={toggleLeft}
          title={leftOpen ? '收起左栏' : '展开左栏'}
          aria-label={leftOpen ? '收起左栏' : '展开左栏'}
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: leftOpen ? 'var(--fg-secondary)' : 'var(--fg-muted)' }}
        >
          <PanelLeft size={15} />
        </button>

        {session?.parent_id && (
          <button
            type="button"
            onClick={() => onSelectParentSession(session.parent_id!)}
            className="flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
            style={{
              backgroundColor: 'var(--accent-iris-soft)',
              border: '1px solid var(--accent-iris-border)',
              color: 'var(--accent-iris-solid)',
            }}
          >
            <ArrowLeft size={11} />
            <span>返回父会话</span>
          </button>
        )}

        <h1 className="truncate text-[13.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
          {session?.title ?? '未选择会话'}
        </h1>

        {session?.forked_at_seq !== null && session?.forked_at_seq !== undefined && (
          <span
            className="tabular-nums inline-flex shrink-0 items-center gap-1 rounded-[4px] px-1.5 py-0.5 font-mono text-[10.5px]"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-card)',
              color: 'var(--fg-muted)',
            }}
          >
            <GitBranch size={10} />
            Fork #{session.forked_at_seq}
          </span>
        )}
      </div>

      {/* Center: Compact Execution Mode Segmented Switcher */}
      <div
        className="hidden h-[30px] shrink-0 items-center rounded-[8px] p-0.5 md:flex"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          border: '1px solid var(--border-subtle)',
        }}
        role="group"
        aria-label="执行模式"
      >
        {(['standard', 'plan', 'goal'] as const).map((m) => {
          const active = mode === m;
          const meta = MODE_META[m];
          return (
            <button
              key={m}
              type="button"
              disabled={isStreaming}
              onClick={() => setMode(m)}
              className="flex h-[24px] items-center gap-1.5 rounded-[6px] px-2.5 text-[11.5px] font-medium transition-all disabled:opacity-60"
              style={{
                backgroundColor: active ? 'var(--bg-tonal-4)' : 'transparent',
                boxShadow: active ? 'var(--bevel-specular)' : 'none',
                color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
                transitionDuration: 'var(--dur-normal)',
                transitionTimingFunction: 'var(--ease-spring-snappy)',
              }}
            >
              <span
                className="h-1.5 w-1.5 rounded-full"
                style={{
                  backgroundColor: meta.colorVar,
                  opacity: active ? 1 : 0.45,
                }}
              />
              <span>{meta.label}</span>
            </button>
          );
        })}
      </div>

      {/* Right: Model Capsule + Theme Toggle + Inspector Toggle */}
      <div className="flex shrink-0 items-center gap-1.5">
        <div ref={modelMenuRef} className="relative">
          <button
            type="button"
            onClick={() => setModelMenuOpen((v) => !v)}
            className="flex h-[28px] max-w-[190px] items-center gap-1.5 rounded-full px-2.5 text-[11.5px] transition-colors hover:bg-[var(--bg-tonal-4)]"
            style={{
              backgroundColor: 'var(--bg-tonal-3)',
              border: '1px solid var(--border-card)',
              boxShadow: 'var(--bevel-specular)',
              color: 'var(--fg-secondary)',
            }}
            title="选择当前会话使用的模型密钥"
          >
            <Cpu size={12} className="shrink-0" style={{ color: 'var(--mode-accent)' }} />
            <span className="truncate font-mono">{displayModel}</span>
            <ChevronDown size={11} className="shrink-0" style={{ color: 'var(--fg-muted)' }} />
          </button>

          {modelMenuOpen && (
            <div className="optical-popover absolute right-0 top-[34px] z-40 w-[250px] rounded-[10px] p-1.5">
              <div className="px-2 py-1 text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                模型与路由密钥
              </div>
              <button
                type="button"
                onClick={() => {
                  setSelectedApiKeyId(null);
                  setModelMenuOpen(false);
                }}
                className="flex w-full items-center justify-between rounded-[6px] px-2 py-1.5 text-left text-[12px] hover:bg-[var(--hover-wash)]"
                style={{
                  backgroundColor: selectedApiKeyId === null ? 'var(--bg-tonal-4)' : undefined,
                  color: 'var(--fg-primary)',
                }}
              >
                <span>自动解析（优先激活 BYOK）</span>
              </button>
              {apiKeys.map((k) => (
                <button
                  key={k.id}
                  type="button"
                  onClick={() => {
                    setSelectedApiKeyId(k.id);
                    setModelMenuOpen(false);
                  }}
                  className="mt-0.5 flex w-full flex-col rounded-[6px] px-2 py-1.5 text-left hover:bg-[var(--hover-wash)]"
                  style={{
                    backgroundColor: selectedApiKeyId === k.id ? 'var(--bg-tonal-4)' : undefined,
                  }}
                >
                  <span className="truncate text-[12px] font-medium" style={{ color: 'var(--fg-primary)' }}>
                    {k.label}
                  </span>
                  <span className="truncate font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
                    {k.default_model} · {k.masked_key}
                  </span>
                </button>
              ))}
              <div className="mt-1 pt-1" style={{ borderTop: '1px solid var(--border-subtle)' }}>
                <button
                  type="button"
                  onClick={() => {
                    setModelMenuOpen(false);
                    setByokModalOpen(true);
                  }}
                  className="w-full rounded-[6px] px-2 py-1.5 text-left text-[12px] font-medium hover:bg-[var(--hover-wash)]"
                  style={{ color: 'var(--accent-cobalt-solid)' }}
                >
                  管理 BYOK 密钥…
                </button>
              </div>
            </div>
          )}
        </div>

        <button
          type="button"
          onClick={toggleTheme}
          title={theme === 'dark' ? '切换白昼冷晶主题' : '切换深空黑曜主题'}
          aria-label="切换深浅主题"
          className="flex h-7 w-7 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{ color: 'var(--fg-secondary)' }}
        >
          {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
        </button>

        <button
          type="button"
          onClick={toggleRight}
          title={rightOpen ? '收起白盒 Inspector' : '展开白盒 Inspector'}
          aria-label="切换右侧 Inspector"
          className="relative flex h-7 items-center gap-1.5 rounded-[6px] px-2 text-[12px] font-medium transition-colors"
          style={{
            backgroundColor: rightOpen ? 'var(--mode-accent-soft)' : 'transparent',
            border: `1px solid ${rightOpen ? 'var(--mode-accent-border)' : 'var(--border-subtle)'}`,
            color: rightOpen ? 'var(--mode-accent)' : 'var(--fg-secondary)',
          }}
        >
          <PanelRight size={14} />
          <span className="hidden sm:inline">Inspector</span>
          {inspectorPulse && (
            <span
              className="animate-rev-pulse absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full"
              style={{ backgroundColor: 'var(--accent-emerald-solid)' }}
            />
          )}
        </button>
      </div>
    </header>
  );
}
