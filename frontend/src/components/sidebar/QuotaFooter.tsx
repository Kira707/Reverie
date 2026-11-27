import { KeyRound, LogOut, Moon, Sun } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { useUiStore } from '@/stores/uiStore';

interface QuotaFooterProps {
  onLogout: () => void;
}

export function QuotaFooter({ onLogout }: QuotaFooterProps) {
  const { user, quota, apiKeys } = useAuthStore();
  const { theme, toggleTheme, setByokModalOpen } = useUiStore();

  const hasActiveByok = apiKeys.some((k) => k.is_active);
  const used = quota?.quota_usd_used ?? 0;
  const limit = quota?.quota_usd_limit ?? 0;
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;

  return (
    <div
      className="flex h-[84px] shrink-0 flex-col justify-between px-3 py-2.5"
      style={{ borderTop: '1px solid var(--border-subtle)' }}
    >
      {/* Quota Progress Row */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between gap-2 text-[11.5px]">
          <span className="tabular-nums font-mono" style={{ color: 'var(--fg-muted)' }}>
            Quota: ${used.toFixed(2)} / ${limit.toFixed(2)}
          </span>
          {hasActiveByok ? (
            <span
              className="rounded-full px-1.5 py-0.5 font-mono text-[10px] font-medium leading-none"
              style={{
                backgroundColor: 'var(--accent-emerald-soft)',
                border: '1px solid var(--accent-emerald-border)',
                color: 'var(--accent-emerald-solid)',
              }}
            >
              BYOK
            </span>
          ) : (
            <span className="truncate text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
              {user?.username ?? ''}
            </span>
          )}
        </div>
        <div
          className="h-[3px] w-full overflow-hidden rounded-full"
          style={{ backgroundColor: 'var(--bg-tonal-0)' }}
        >
          <div
            className="h-full rounded-full transition-[width]"
            style={{
              width: `${pct}%`,
              backgroundColor:
                pct >= 85
                  ? 'var(--accent-coral-solid)'
                  : pct >= 70
                    ? 'var(--accent-amber-solid)'
                    : 'var(--accent-cobalt-solid)',
              transitionDuration: 'var(--dur-normal)',
            }}
          />
        </div>
      </div>

      {/* Action Buttons Row */}
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => setByokModalOpen(true)}
          className="flex h-[30px] flex-1 items-center justify-center gap-1.5 rounded-[6px] text-[12px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{
            border: '1px solid var(--border-subtle)',
            color: 'var(--fg-secondary)',
          }}
        >
          <KeyRound size={13} />
          <span>密钥设置</span>
        </button>

        <button
          type="button"
          onClick={toggleTheme}
          title={theme === 'dark' ? '切换白昼冷晶主题' : '切换深空黑曜主题'}
          aria-label="切换主题"
          className="flex h-[30px] w-[30px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{
            border: '1px solid var(--border-subtle)',
            color: 'var(--fg-secondary)',
          }}
        >
          {theme === 'dark' ? <Sun size={13} /> : <Moon size={13} />}
        </button>

        <button
          type="button"
          onClick={onLogout}
          title="退出登录"
          aria-label="退出登录"
          className="flex h-[30px] w-[30px] shrink-0 items-center justify-center rounded-[6px] transition-colors hover:bg-[var(--hover-wash)]"
          style={{
            border: '1px solid var(--border-subtle)',
            color: 'var(--fg-muted)',
          }}
        >
          <LogOut size={13} />
        </button>
      </div>
    </div>
  );
}
