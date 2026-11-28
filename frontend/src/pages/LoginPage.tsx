import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Moon, Sun } from 'lucide-react';
import { ReverieLogo } from '@/components/common/ReverieLogo';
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
  const [displayName, setDisplayName] = useState('');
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
        // Captured in store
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
      setLocalError('密码至少需要 8 位字符');
      return;
    }
    if (inviteCode.trim().length < 4) {
      setLocalError('请输入有效的邀请码');
      return;
    }

    try {
      await register({
        username: username.trim(),
        display_name: displayName.trim() || undefined,
        email: email.trim(),
        password,
        invite_code: inviteCode.trim(),
      });
      navigate('/workbench', { replace: true });
    } catch {
      // Captured in store
    }
  };

  const displayError = localError ?? error;

  return (
    <div
      className="rev-composer-aura relative flex h-full w-full flex-col items-center justify-center overflow-auto px-4 py-8"
      style={{ backgroundColor: 'var(--bg-canvas)', color: 'var(--fg-primary)' }}
    >
      {/* Top-right Theme Toggle */}
      <button
        type="button"
        onClick={toggleTheme}
        className="fixed right-5 top-5 z-10 flex h-9 items-center gap-1.5 rounded-full px-3.5 text-[12.5px] transition-colors hover:bg-[var(--hover-wash)]"
        style={{
          backgroundColor: 'var(--bg-surface)',
          boxShadow: 'var(--shadow-bubble)',
          color: 'var(--fg-secondary)',
        }}
        aria-label="切换主题"
      >
        {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
        <span>{theme === 'dark' ? '浅色模式' : '深色模式'}</span>
      </button>

      <div
        className="relative z-10 w-full max-w-[420px] rounded-[22px] p-8"
        style={{
          backgroundColor: 'var(--bg-surface)',
          boxShadow: 'var(--shadow-composer)',
        }}
      >
        {/* Brand Header */}
        <div className="mb-6 flex flex-col items-center text-center">
          <ReverieLogo height={44} />
          <p className="mt-2 text-[13.5px]" style={{ color: 'var(--fg-muted)' }}>
            轻量、通透的智能协作工作台
          </p>
        </div>

        {/* Clean Mode Switcher */}
        <div
          className="mb-6 grid grid-cols-2 rounded-[12px] p-1"
          style={{ backgroundColor: 'var(--bg-subtle)' }}
        >
          <button
            type="button"
            onClick={() => switchTab('login')}
            className="h-9 rounded-[9px] text-[13.5px] font-medium transition-all"
            style={{
              backgroundColor: tab === 'login' ? 'var(--bg-surface)' : 'transparent',
              boxShadow: tab === 'login' ? 'var(--shadow-card)' : 'none',
              color: tab === 'login' ? 'var(--fg-primary)' : 'var(--fg-muted)',
            }}
          >
            登录
          </button>
          <button
            type="button"
            onClick={() => switchTab('register')}
            className="h-9 rounded-[9px] text-[13.5px] font-medium transition-all"
            style={{
              backgroundColor: tab === 'register' ? 'var(--bg-surface)' : 'transparent',
              boxShadow: tab === 'register' ? 'var(--shadow-card)' : 'none',
              color: tab === 'register' ? 'var(--fg-primary)' : 'var(--fg-muted)',
            }}
          >
            注册
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          {tab === 'login' ? (
            <>
              <div>
                <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  用户名或邮箱
                </label>
                <input
                  type="text"
                  autoComplete="username"
                  value={usernameOrEmail}
                  onChange={(e) => setUsernameOrEmail(e.target.value)}
                  placeholder="请输入用户名或邮箱"
                  className="h-10 w-full rounded-[10px] px-3.5 text-[13.5px] outline-none transition-shadow focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>
              <div>
                <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  密码
                </label>
                <input
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="请输入密码"
                  className="h-10 w-full rounded-[10px] px-3.5 text-[13.5px] outline-none transition-shadow focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>
            </>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                    用户名
                  </label>
                  <input
                    type="text"
                    autoComplete="username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="alice"
                    className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                    style={{ backgroundColor: 'var(--bg-subtle)' }}
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                    昵称（可选）
                  </label>
                  <input
                    type="text"
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="Alice"
                    className="h-10 w-full rounded-[10px] px-3 text-[13.5px] outline-none focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                    style={{ backgroundColor: 'var(--bg-subtle)' }}
                  />
                </div>
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  邮箱
                </label>
                <input
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="alice@example.com"
                  className="h-10 w-full rounded-[10px] px-3.5 text-[13.5px] outline-none focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  密码（至少 8 位）
                </label>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="请输入至少 8 位密码"
                  className="h-10 w-full rounded-[10px] px-3.5 text-[13.5px] outline-none focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px]" style={{ color: 'var(--fg-secondary)' }}>
                  邀请码
                </label>
                <input
                  type="text"
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder="请输入邀请码"
                  className="h-10 w-full rounded-[10px] px-3.5 font-mono text-[13px] outline-none focus:ring-2 focus:ring-[var(--accent-cobalt-border)]"
                  style={{ backgroundColor: 'var(--bg-subtle)' }}
                />
              </div>
            </>
          )}

          {displayError && (
            <div
              role="alert"
              className="rounded-[10px] px-3.5 py-2.5 text-[12.5px]"
              style={{
                backgroundColor: 'var(--accent-coral-soft)',
                color: 'var(--accent-coral-solid)',
              }}
            >
              {displayError}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="mt-2 flex h-10 w-full items-center justify-center rounded-[11px] text-[14px] font-medium text-white transition-opacity hover:opacity-95 disabled:opacity-55"
            style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
          >
            {loading ? '处理中…' : tab === 'login' ? '登录' : '完成注册'}
          </button>
        </form>
      </div>
    </div>
  );
}
