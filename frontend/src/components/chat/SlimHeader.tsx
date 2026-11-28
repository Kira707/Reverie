import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ChevronDown,
  Cpu,
  GitBranch,
  Menu,
  Moon,
  PanelLeft,
  PanelRight,
  Square,
  Sun,
} from 'lucide-react';
import { useIsMobile } from '@/components/layout/ThreePaneShell';
import { ModelParamsPopover } from '@/components/settings/ModelParamsPopover';
import { inferModelProfile, resolveModelParamWarnings } from '@/core/eventProjector';
import { useAuthStore } from '@/stores/authStore';
import { useSessionStore } from '@/stores/sessionStore';
import { useUiStore } from '@/stores/uiStore';
import type { ExecutionMode, SessionDetailOut } from '@/types/api';

interface SlimHeaderProps {
  session: SessionDetailOut | null;
  activeModel: string;
  waterlinePct?: number;
  parentSessionTitle?: string | null;
  onSelectParentSession: (parentId: string) => void;
}

const MODE_ORDER: readonly ExecutionMode[] = ['standard', 'plan', 'goal'];

const MODE_META: Record<ExecutionMode, { label: string; colorVar: string }> = {
  standard: { label: 'Standard', colorVar: 'var(--accent-cobalt-solid)' },
  plan: { label: 'Plan', colorVar: 'var(--accent-iris-solid)' },
  goal: { label: 'Goal', colorVar: 'var(--accent-amber-solid)' },
};

export function SlimHeader({
  session,
  activeModel,
  waterlinePct = 0,
  parentSessionTitle,
  onSelectParentSession,
}: SlimHeaderProps) {
  const isMobile = useIsMobile();
  const {
    theme,
    toggleTheme,
    mode,
    setMode,
    leftOpen,
    toggleLeft,
    rightOpen,
    toggleRight,
    openInspectorTab,
    inspectorPulse,
  } = useUiStore();
  const { apiKeys } = useAuthStore();
  const {
    selectedApiKeyId,
    modelOverrides,
    reasoningEffort,
    isStreaming,
    interruptActiveTurn,
  } = useSessionStore();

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

  const profile = inferModelProfile(displayModel);
  const paramWarnings = resolveModelParamWarnings(
    displayModel,
    modelOverrides,
    profile.supportsReasoning ? reasoningEffort : undefined,
  );

  const activeModeIndex = Math.max(0, MODE_ORDER.indexOf(mode));
  const activeModeMeta = MODE_META[mode];

  // Compact 48px Mobile Header (< 768px): Hamburger + Mode Badge + Mini Waterline % + Interrupt + Sheet Toggle
  if (isMobile) {
    const cycleMode = () => {
      if (isStreaming) return;
      const next = MODE_ORDER[(activeModeIndex + 1) % MODE_ORDER.length]!;
      setMode(next);
    };

    return (
      <header
        data-testid="mobile-slim-header"
        className="relative z-20 flex h-[48px] shrink-0 items-center justify-between gap-2 px-2.5"
        style={{
          backgroundColor: 'var(--bg-tonal-2)',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <button
            type="button"
            data-testid="mobile-menu-btn"
            onClick={toggleLeft}
            aria-label="打开项目与会话抽屉"
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[6px] hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-primary)' }}
          >
            <Menu size={17} />
          </button>

          <button
            type="button"
            onClick={cycleMode}
            disabled={isStreaming}
            className="flex h-6 shrink-0 items-center gap-1.5 rounded-full px-2 text-[11px] font-medium"
            style={{
              backgroundColor: 'var(--bg-tonal-3)',
              border: '1px solid var(--border-card)',
              color: 'var(--fg-primary)',
            }}
          >
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{ backgroundColor: activeModeMeta.colorVar }}
            />
            <span>{activeModeMeta.label}</span>
          </button>

          <span className="truncate text-[12.5px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
            {session?.title ?? 'Reverie'}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            data-testid="mobile-waterline-btn"
            onClick={() => openInspectorTab('prompt')}
            className="tabular-nums rounded-full px-2 py-0.5 font-mono text-[11px]"
            style={{
              backgroundColor: 'var(--bg-tonal-0)',
              border: '1px solid var(--border-card)',
              color:
                waterlinePct > 85
                  ? 'var(--accent-coral-solid)'
                  : waterlinePct >= 70
                    ? 'var(--accent-amber-solid)'
                    : 'var(--accent-cobalt-solid)',
            }}
          >
            {waterlinePct}%
          </button>

          {isStreaming && (
            <button
              type="button"
              onClick={() => void interruptActiveTurn()}
              aria-label="停止生成"
              className="flex h-7 w-7 items-center justify-center rounded-[6px] text-white"
              style={{ backgroundColor: 'var(--accent-coral-solid)' }}
            >
              <Square size={11} fill="currentColor" />
            </button>
          )}

          <button
            type="button"
            data-testid="mobile-inspector-btn"
            onClick={toggleRight}
            aria-label="打开底部检查器抽屉"
            className="flex h-7 w-7 items-center justify-center rounded-[6px]"
            style={{
              backgroundColor: rightOpen ? 'var(--mode-accent-soft)' : 'transparent',
              border: `1px solid ${rightOpen ? 'var(--mode-accent-border)' : 'var(--border-subtle)'}`,
              color: rightOpen ? 'var(--mode-accent)' : 'var(--fg-secondary)',
            }}
          >
            <PanelRight size={14} />
          </button>
        </div>
      </header>
    );
  }

  return (
    <header
      className="relative z-20 flex h-[48px] shrink-0 items-center justify-between gap-3 px-3"
      style={{
        backgroundColor: 'var(--bg-tonal-2)',
        borderBottom: '1px solid var(--border-subtle)',
      }}
    >
      {/* Left: Sidebar Toggle + Session Title / Subagent Breadcrumb */}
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
            className="flex shrink-0 items-center gap-1 rounded-full px-2.5 py-0.5 text-[11.5px] font-medium transition-colors hover:bg-[var(--hover-wash)]"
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

        <div className="flex min-w-0 items-center gap-1.5">
          {session?.parent_id && parentSessionTitle && (
            <>
              <span className="max-w-[120px] truncate text-[12px]" style={{ color: 'var(--fg-muted)' }}>
                {parentSessionTitle}
              </span>
              <span className="text-[12px]" style={{ color: 'var(--fg-placeholder)' }}>
                /
              </span>
            </>
          )}
          <h1 className="truncate text-[13.5px] font-semibold" style={{ color: 'var(--fg-primary)' }}>
            {session?.title ?? '未选择会话'}
          </h1>
        </div>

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

      {/* Center: Execution Mode 3-State Segmented Switcher with Spring Thumb */}
      <div
        className="relative hidden h-[30px] shrink-0 grid-cols-3 items-center rounded-[8px] p-[3px] lg:grid"
        style={{
          backgroundColor: 'var(--bg-tonal-1)',
          border: '1px solid var(--border-subtle)',
          width: '234px',
        }}
        role="group"
        aria-label="执行模式"
      >
        <span
          aria-hidden="true"
          className="pointer-events-none absolute left-[3px] top-[3px] h-[22px] w-[76px] rounded-[6px] transition-transform"
          style={{
            backgroundColor: 'var(--bg-tonal-4)',
            boxShadow: 'var(--bevel-specular)',
            transform: `translateX(${activeModeIndex * 76}px)`,
            transitionDuration: 'var(--dur-normal)',
            transitionTimingFunction: 'var(--ease-spring-snappy)',
          }}
        />
        {MODE_ORDER.map((m) => {
          const active = mode === m;
          const meta = MODE_META[m];
          return (
            <button
              key={m}
              type="button"
              disabled={isStreaming}
              onClick={() => setMode(m)}
              className="relative z-10 flex h-[22px] items-center justify-center gap-1.5 rounded-[6px] text-[11.5px] font-medium transition-colors disabled:opacity-60"
              style={{
                color: active ? 'var(--fg-primary)' : 'var(--fg-muted)',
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

      {/* Right: Model & Params Capsule + Theme Toggle + Inspector Toggle */}
      <div className="flex shrink-0 items-center gap-1.5">
        <div ref={modelMenuRef} className="relative flex items-center gap-1">
          <button
            type="button"
            onClick={() => setModelMenuOpen((v) => !v)}
            className="flex h-[28px] max-w-[140px] items-center gap-1.5 rounded-full px-2.5 text-[11.5px] transition-colors hover:bg-[var(--bg-tonal-4)] xl:max-w-[190px]"
            style={{
              backgroundColor: 'var(--bg-tonal-3)',
              border: '1px solid var(--border-card)',
              boxShadow: 'var(--bevel-specular)',
              color: 'var(--fg-secondary)',
            }}
            title="模型路由与采样参数设置"
          >
            <Cpu size={12} className="shrink-0" style={{ color: 'var(--mode-accent)' }} />
            <span className="truncate font-mono">{displayModel}</span>
            {modelOverrides.temperature !== undefined && (
              <span className="tabular-nums hidden font-mono text-[10px] sm:inline" style={{ color: 'var(--fg-muted)' }}>
                T={modelOverrides.temperature.toFixed(1)}
              </span>
            )}
            <ChevronDown size={11} className="shrink-0" style={{ color: 'var(--fg-muted)' }} />
          </button>

          {paramWarnings.length > 0 && (
            <span
              title={paramWarnings.map((w) => w.detail).join('\n')}
              className="h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: 'var(--accent-amber-solid)' }}
            />
          )}

          {modelMenuOpen && (
            <ModelParamsPopover
              displayModel={displayModel}
              onClose={() => setModelMenuOpen(false)}
            />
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
