import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { KeyRound, Layers, Moon, Sparkles, Sun } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { useUiStore } from '@/stores/uiStore';

type AuthTab = 'login' | 'register';

export function LoginPage() {
  const navigate = useNavigate();
  const { user, login, register, loading, error, clearError } = useAuthStore();
  const { theme, toggleTheme } = useUiStore();

  const [tab, setTab] = useState<AuthTab>('login');
  const [usernameOrEmail, setUsernameOrEmail] = useState('');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [inviteCode, setInviteCode] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    if (user) {
      navigate('/workbench', { replace: true });
    }
  }, [user, navigate]);

  const switchTab = (next: AuthTab) => {
    setTab(next);
    setLocalError(null);
    clearError();
  };

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setLocalError(null);

    if (tab === 'login') {
      if (!usernameOrEmail.trim() || !password) {
        setLocalError('请输入用户名/邮箱与密码');
        return;
      }
      try {
        await login({ username_or_email: usernameOrEmail.trim(), password });
        navigate('/workbench', { replace: true });
      } catch {
        // Error captured in authStore
      }
      return;
    }

    if (username.trim().length < 2) {
      setLocalError('用户名至少需要 2 个字符');
      return;
    }
    if (!email.includes('@')) {
      setLocalError('请输入有效的邮箱地址');
      return;
    }
    if (password.length < 8) {
      setLocalError('注册密码至少需要 8 位字符');
      return;
    }
    if (inviteCode.trim().length < 4) {
      setLocalError('请输入有效的邀请码');
      return;
    }

    try {
      await register({
        username: username.trim(),
        email: email.trim(),
        password,
        invite_code: inviteCode.trim(),
      });
      navigate('/workbench', { replace: true });
    } catch {
      // Error captured in authStore
    }
  };

  const displayError = localError ?? error;

  return (
    <div
      className="relative flex h-full w-full flex-col items-center justify-center overflow-auto px-4 py-8"
      style={{ backgroundColor: 'var(--bg-tonal-2)', color: 'var(--fg-primary)' }}
    >
      {/* Top-right Theme Toggle */}
      <button
        type="button"
        onClick={toggleTheme}
        className="optical-card fixed right-5 top-5 flex items-center gap-1.5 rounded-[8px] px-3 py-1.5 text-[12px] transition-colors hover:bg-[var(--bg-tonal-4)]"
        style={{ color: 'var(--fg-secondary)' }}
        aria-label="切换深浅主题"
      >
        {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
        <span>{theme === 'dark' ? '白昼冷晶' : '深空黑曜'}</span>
      </button>

      <div className="optical-card w-full max-w-[420px] rounded-[14px] p-7">
        {/* Brand Header */}
        <div className="mb-6 flex items-start gap-3">
          <div
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px]"
            style={{
              backgroundColor: 'var(--accent-cobalt-soft)',
              border: '1px solid var(--accent-cobalt-border)',
              color: 'var(--accent-cobalt-solid)',
            }}
          >
            <Layers size={19} />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-[18px] font-semibold tracking-tight">Reverie</h1>
              <span
                className="rounded-full px-2 py-0.5 font-mono text-[10.5px] font-medium"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: '1px solid var(--border-subtle)',
                  color: 'var(--fg-muted)',
                }}
              >
                M1 Workbench
              </span>
            </div>
            <p className="mt-0.5 text-[12.5px]" style={{ color: 'var(--fg-muted)' }}>
              基于事件溯源与确定性投影的白盒 Agent 运行时
            </p>
          </div>
        </div>

        {/* Dual-mode Segmented Control */}
        <div
          className="relative mb-5 grid grid-cols-2 rounded-[8px] p-1"
          style={{
            backgroundColor: 'var(--bg-tonal-1)',
            border: '1px solid var(--border-subtle)',
          }}
        >
          <button
            type="button"
            onClick={() => switchTab('login')}
            className="relative z-10 h-8 rounded-[6px] text-[13px] font-medium transition-all"
            style={{
              backgroundColor: tab === 'login' ? 'var(--bg-tonal-4)' : 'transparent',
              boxShadow: tab === 'login' ? 'var(--bevel-specular)' : 'none',
              color: tab === 'login' ? 'var(--fg-primary)' : 'var(--fg-muted)',
              transitionDuration: 'var(--dur-normal)',
              transitionTimingFunction: 'var(--ease-spring-snappy)',
            }}
          >
            账号登录
          </button>
          <button
            type="button"
            onClick={() => switchTab('register')}
            className="relative z-10 h-8 rounded-[6px] text-[13px] font-medium transition-all"
            style={{
              backgroundColor: tab === 'register' ? 'var(--bg-tonal-4)' : 'transparent',
              boxShadow: tab === 'register' ? 'var(--bevel-specular)' : 'none',
              color: tab === 'register' ? 'var(--fg-primary)' : 'var(--fg-muted)',
              transitionDuration: 'var(--dur-normal)',
              transitionTimingFunction: 'var(--ease-spring-snappy)',
            }}
          >
            邀请码注册
          </button>
        </div>

        {/* Form */}
        <form onSubmit={handleSubmit} className="space-y-3.5">
          {tab === 'login' ? (
            <>
              <div>
                <label className="mb-1.5 block text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  用户名或邮箱
                </label>
                <input
                  type="text"
                  autoComplete="username"
                  value={usernameOrEmail}
                  onChange={(e) => setUsernameOrEmail(e.target.value)}
                  placeholder="username 或 name@example.com"
                  className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none transition-colors"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-primary)',
                  }}
                />
              </div>
              <div>
                <label className="mb-1.5 block text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  密码
                </label>
                <input
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="请输入密码"
                  className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none transition-colors"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                    color: 'var(--fg-primary)',
                  }}
                />
              </div>
            </>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                    用户名
                  </label>
                  <input
                    type="text"
                    autoComplete="username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="alice"
                    className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none"
                    style={{
                      backgroundColor: 'var(--bg-tonal-0)',
                      border: '1px solid var(--border-card)',
                    }}
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                    邮箱
                  </label>
                  <input
                    type="email"
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="alice@lab.dev"
                    className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none"
                    style={{
                      backgroundColor: 'var(--bg-tonal-0)',
                      border: '1px solid var(--border-card)',
                    }}
                  />
                </div>
              </div>

              <div>
                <label className="mb-1.5 block text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  密码（至少 8 位）
                </label>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="至少 8 位字符"
                  className="h-9 w-full rounded-[6px] px-3 text-[13px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                  }}
                />
              </div>

              <div>
                <label className="mb-1.5 flex items-center gap-1.5 text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
                  <KeyRound size={12} />
                  <span>邀请码</span>
                </label>
                <input
                  type="text"
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder="REV-XXXXXXXX"
                  className="h-9 w-full rounded-[6px] px-3 font-mono text-[13px] outline-none"
                  style={{
                    backgroundColor: 'var(--bg-tonal-0)',
                    border: '1px solid var(--border-card)',
                  }}
                />
              </div>

              <div
                className="flex items-start gap-2 rounded-[8px] px-3 py-2 text-[11.5px]"
                style={{
                  backgroundColor: 'var(--accent-cobalt-soft)',
                  border: '1px solid var(--accent-cobalt-border)',
                  color: 'var(--fg-secondary)',
                }}
              >
                <Sparkles size={13} className="mt-0.5 shrink-0" style={{ color: 'var(--accent-cobalt-solid)' }} />
                <span>注册核销邀请码后，系统将自动创建预置论文工作区 Reverie Paper Demo 与初始试用额度。</span>
              </div>
            </>
          )}

          {displayError && (
            <div
              role="alert"
              className="rounded-[8px] px-3 py-2 text-[12px]"
              style={{
                backgroundColor: 'var(--accent-coral-soft)',
                border: '1px solid var(--accent-coral-border)',
                color: 'var(--accent-coral-solid)',
              }}
            >
              {displayError}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="mt-1 flex h-9 w-full items-center justify-center rounded-[8px] text-[13px] font-medium text-white transition-opacity disabled:opacity-55"
            style={{
              backgroundColor: 'var(--accent-cobalt-solid)',
              boxShadow: 'var(--bevel-specular)',
            }}
          >
            {loading ? '处理中…' : tab === 'login' ? '进入光学工作台' : '核销邀请码并注册'}
          </button>
        </form>
      </div>

      <p className="mt-5 font-mono text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
        reverie_runtime · Event Sourcing · Deterministic Prefix Cache Projection
      </p>
    </div>
  );
}
