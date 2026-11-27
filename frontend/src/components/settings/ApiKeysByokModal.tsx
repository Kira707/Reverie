import { useState } from 'react';
import { Check, KeyRound, Plus, Trash2, X } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { useUiStore } from '@/stores/uiStore';

export function ApiKeysByokModal() {
  const { byokModalOpen, setByokModalOpen, showToast } = useUiStore();
  const { apiKeys, addApiKey, patchApiKey, removeApiKey } = useAuthStore();

  const [provider, setProvider] = useState('openai_compatible');
  const [label, setLabel] = useState('');
  const [baseUrl, setBaseUrl] = useState('https://ark.cn-beijing.volces.com/api/coding/v3');
  const [apiKey, setApiKey] = useState('');
  const [defaultModel, setDefaultModel] = useState('ark-code-latest');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!byokModalOpen) return null;

  const handleAdd = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError(null);
    if (!label.trim() || !baseUrl.trim() || !apiKey.trim() || !defaultModel.trim()) {
      setError('请完整填写标签、端点、密钥与默认模型');
      return;
    }
    setSubmitting(true);
    try {
      await addApiKey({
        provider,
        label: label.trim(),
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        default_model: defaultModel.trim(),
        is_active: true,
      });
      setLabel('');
      setApiKey('');
      showToast('BYOK 密钥已加密保存', 'success');
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存密钥失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"
      onClick={() => setByokModalOpen(false)}
    >
      <div
        className="optical-card w-full max-w-[540px] rounded-[14px] p-5"
        style={{ boxShadow: 'var(--shadow-popover)' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <KeyRound size={16} style={{ color: 'var(--accent-cobalt-solid)' }} />
            <h2 className="text-[15px] font-semibold">BYOK 模型密钥管理（AES-256-GCM 加密）</h2>
          </div>
          <button
            type="button"
            onClick={() => setByokModalOpen(false)}
            className="rounded p-1 hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
          >
            <X size={15} />
          </button>
        </div>

        {/* Existing Keys */}
        <div className="mb-4 space-y-2">
          {apiKeys.length === 0 ? (
            <div
              className="rounded-[8px] px-3 py-3 text-[12px]"
              style={{
                backgroundColor: 'var(--bg-tonal-0)',
                border: '1px solid var(--border-subtle)',
                color: 'var(--fg-muted)',
              }}
            >
              尚未配置个人密钥，当前使用平台试用额度与默认模型。
            </div>
          ) : (
            apiKeys.map((k) => (
              <div
                key={k.id}
                className="flex items-center justify-between gap-3 rounded-[8px] px-3 py-2"
                style={{
                  backgroundColor: 'var(--bg-tonal-0)',
                  border: `1px solid ${k.is_active ? 'var(--accent-emerald-border)' : 'var(--border-subtle)'}`,
                }}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate text-[12.5px] font-medium">{k.label}</span>
                    <span className="font-mono text-[11px]" style={{ color: 'var(--fg-muted)' }}>
                      {k.default_model}
                    </span>
                  </div>
                  <div className="truncate font-mono text-[11px]" style={{ color: 'var(--fg-placeholder)' }}>
                    {k.masked_key} · {k.base_url}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => void patchApiKey(k.id, { is_active: !k.is_active })}
                    className="flex items-center gap-1 rounded-[6px] px-2 py-1 text-[11px]"
                    style={{
                      backgroundColor: k.is_active ? 'var(--accent-emerald-soft)' : 'var(--bg-tonal-3)',
                      color: k.is_active ? 'var(--accent-emerald-solid)' : 'var(--fg-muted)',
                    }}
                  >
                    {k.is_active && <Check size={11} />}
                    <span>{k.is_active ? '已启用' : '启用'}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => void removeApiKey(k.id)}
                    className="rounded p-1 hover:bg-[var(--hover-wash)]"
                    style={{ color: 'var(--fg-muted)' }}
                    title="删除密钥"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>

        {/* Add Key Form */}
        <form
          onSubmit={handleAdd}
          className="space-y-3 pt-3"
          style={{ borderTop: '1px solid var(--border-subtle)' }}
        >
          <div className="text-[12px] font-medium" style={{ color: 'var(--fg-secondary)' }}>
            新增 OpenAI 兼容端点密钥
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <input
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="配置名称（如：火山方舟 Coding）"
              className="h-8 rounded-[6px] px-2.5 text-[12.5px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            />
            <input
              type="text"
              value={defaultModel}
              onChange={(e) => setDefaultModel(e.target.value)}
              placeholder="默认模型 ID"
              className="h-8 rounded-[6px] px-2.5 font-mono text-[12px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            />
          </div>
          <input
            type="url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="Base URL（例如 https://ark.cn-beijing.volces.com/api/coding/v3）"
            className="h-8 w-full rounded-[6px] px-2.5 font-mono text-[12px] outline-none"
            style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
          />
          <div className="grid grid-cols-[1fr_auto] gap-2.5">
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="输入 API Key（仅加密入库，前端永不明文回显）"
              className="h-8 rounded-[6px] px-2.5 font-mono text-[12px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            />
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
              className="h-8 rounded-[6px] px-2 text-[12px] outline-none"
              style={{ backgroundColor: 'var(--bg-tonal-0)', border: '1px solid var(--border-card)' }}
            >
              <option value="openai_compatible">OpenAI 兼容</option>
              <option value="volcengine_ark">火山方舟</option>
              <option value="deepseek">DeepSeek</option>
            </select>
          </div>

          {error && (
            <div className="text-[12px]" style={{ color: 'var(--accent-coral-solid)' }}>
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setByokModalOpen(false)}
              className="h-8 rounded-[6px] px-3 text-[12px] hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-secondary)' }}
            >
              关闭
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="flex h-8 items-center gap-1 rounded-[6px] px-3 text-[12px] font-medium text-white disabled:opacity-50"
              style={{ backgroundColor: 'var(--accent-cobalt-solid)' }}
            >
              <Plus size={13} />
              <span>{submitting ? '保存中…' : '加密保存密钥'}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
