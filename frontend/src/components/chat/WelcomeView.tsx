import { BarChart3, Code2, Compass, FileText } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';

interface WelcomeViewProps {
  onSelectPrompt: (prompt: string) => void;
}

const EXAMPLE_TASKS = [
  {
    icon: Code2,
    title: '架构审查与重构建议',
    prompt: '帮我梳理当前工作区的代码结构，识别核心模块依赖并给出可落地的优化建议。',
    tint: '#5F72EE',
  },
  {
    icon: FileText,
    title: '深度资料综合研报',
    prompt: '请阅读工作区内的文档资料，提炼核心论点、关键数据与潜在风险，输出结构化摘要。',
    tint: '#9E74E8',
  },
  {
    icon: BarChart3,
    title: '数据分析与洞察报告',
    prompt: '检查工作区中的数据文件，统计关键指标分布、发现异常值并总结趋势洞察。',
    tint: '#D978A8',
  },
  {
    icon: Compass,
    title: '拆解复杂任务方案',
    prompt: '/plan 帮我制定一个清晰的分阶段执行方案，明确里程碑、验证标准与潜在风险。',
    tint: '#3B6CF6',
  },
];

/**
 * Airy Minimalist Welcome Screen:
 * - Centered gradient greeting "欢迎，{用户名}" matching Reverie brand palette.
 * - Borderless translucent example prompts that trigger /api/sessions/quick-start.
 */
export function WelcomeView({ onSelectPrompt }: WelcomeViewProps) {
  const user = useAuthStore((s) => s.user);
  const displayName = user?.display_name || user?.username || '探索者';

  return (
    <div
      data-testid="welcome-view"
      className="flex flex-1 flex-col items-center justify-center px-6 pb-8 pt-6"
    >
      <div className="w-full max-w-[680px] text-center">
        <h1 className="rev-brand-text text-[34px] font-semibold tracking-[-0.025em] sm:text-[40px]">
          欢迎，{displayName}
        </h1>
        <p className="mt-2.5 text-[14.5px]" style={{ color: 'var(--fg-muted)' }}>
          输入你的想法或选择一个场景，即刻开始协作
        </p>

        <div className="mt-9 grid grid-cols-1 gap-2.5 text-left sm:grid-cols-2">
          {EXAMPLE_TASKS.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.title}
                type="button"
                data-testid="welcome-example-card"
                onClick={() => onSelectPrompt(item.prompt)}
                className="group flex items-start gap-3 rounded-[16px] px-4 py-3.5 text-left transition-all hover:-translate-y-[1px]"
                style={{
                  backgroundColor: 'color-mix(in srgb, var(--bg-surface) 78%, transparent)',
                  boxShadow: 'var(--shadow-bubble)',
                }}
              >
                <div
                  className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] transition-transform group-hover:scale-105"
                  style={{
                    backgroundColor: `color-mix(in srgb, ${item.tint} 12%, transparent)`,
                    color: item.tint,
                  }}
                >
                  <Icon size={16} strokeWidth={1.8} />
                </div>
                <div className="min-w-0 flex-1">
                  <div
                    className="text-[13.5px] font-medium"
                    style={{ color: 'var(--fg-primary)' }}
                  >
                    {item.title}
                  </div>
                  <div
                    className="mt-0.5 line-clamp-2 text-[12.5px] leading-[1.5]"
                    style={{ color: 'var(--fg-muted)' }}
                  >
                    {item.prompt.replace(/^\/plan\s+/, '')}
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
