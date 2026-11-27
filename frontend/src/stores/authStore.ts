import { create } from 'zustand';
import {
  createApiKeyApi,
  deleteApiKeyApi,
  getMeApi,
  getQuotaApi,
  listApiKeysApi,
  loginApi,
  logoutApi,
  registerApi,
  setUnauthorizedHandler,
  updateApiKeyApi,
} from '@/api/client';
import type {
  ApiKeyCreate,
  ApiKeyOut,
  ApiKeyUpdate,
  LoginRequest,
  QuotaOut,
  RegisterRequest,
  UserOut,
} from '@/types/api';

interface AuthState {
  user: UserOut | null;
  quota: QuotaOut | null;
  apiKeys: ApiKeyOut[];
  initialized: boolean;
  loading: boolean;
  error: string | null;

  hydrate: () => Promise<void>;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<void>;
  logout: () => Promise<void>;
  refreshQuota: () => Promise<void>;
  refreshApiKeys: () => Promise<void>;
  addApiKey: (payload: ApiKeyCreate) => Promise<ApiKeyOut>;
  patchApiKey: (keyId: string, payload: ApiKeyUpdate) => Promise<ApiKeyOut>;
  removeApiKey: (keyId: string) => Promise<void>;
  clearError: () => void;
}

export const useAuthStore = create<AuthState>((set, get) => {
  setUnauthorizedHandler(() => {
    set({ user: null, quota: null, apiKeys: [] });
  });

  return {
    user: null,
    quota: null,
    apiKeys: [],
    initialized: false,
    loading: false,
    error: null,

    hydrate: async () => {
      if (get().initialized) return;
      set({ loading: true });
      try {
        const user = await getMeApi();
        set({ user, initialized: true, loading: false, error: null });
        await Promise.allSettled([get().refreshQuota(), get().refreshApiKeys()]);
      } catch {
        set({ user: null, quota: null, apiKeys: [], initialized: true, loading: false });
      }
    },

    login: async (payload) => {
      set({ loading: true, error: null });
      try {
        const res = await loginApi(payload);
        set({ user: res.user, initialized: true, loading: false, error: null });
        await Promise.allSettled([get().refreshQuota(), get().refreshApiKeys()]);
      } catch (err) {
        const message = err instanceof Error ? err.message : '登录失败';
        set({ loading: false, error: message });
        throw err;
      }
    },

    register: async (payload) => {
      set({ loading: true, error: null });
      try {
        const res = await registerApi(payload);
        set({ user: res.user, initialized: true, loading: false, error: null });
        await Promise.allSettled([get().refreshQuota(), get().refreshApiKeys()]);
      } catch (err) {
        const message = err instanceof Error ? err.message : '注册失败';
        set({ loading: false, error: message });
        throw err;
      }
    },

    logout: async () => {
      await logoutApi();
      set({ user: null, quota: null, apiKeys: [], error: null });
    },

    refreshQuota: async () => {
      try {
        const quota = await getQuotaApi();
        set({ quota });
      } catch {
        // Ignore transient quota poll error
      }
    },

    refreshApiKeys: async () => {
      try {
        const apiKeys = await listApiKeysApi();
        set({ apiKeys });
      } catch {
        // Ignore transient api key list error
      }
    },

    addApiKey: async (payload) => {
      const created = await createApiKeyApi(payload);
      set((s) => ({ apiKeys: [created, ...s.apiKeys] }));
      return created;
    },

    patchApiKey: async (keyId, payload) => {
      const updated = await updateApiKeyApi(keyId, payload);
      set((s) => ({
        apiKeys: s.apiKeys.map((k) => (k.id === keyId ? updated : k)),
      }));
      return updated;
    },

    removeApiKey: async (keyId) => {
      await deleteApiKeyApi(keyId);
      set((s) => ({ apiKeys: s.apiKeys.filter((k) => k.id !== keyId) }));
    },

    clearError: () => set({ error: null }),
  };
});
