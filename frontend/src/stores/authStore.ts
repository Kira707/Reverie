import { create } from 'zustand';
import {
  createApiKeyApi,
  createProviderApi,
  deleteApiKeyApi,
  deleteProviderApi,
  discoverProviderModelsApi,
  getMeApi,
  getQuotaApi,
  listApiKeysApi,
  listProvidersApi,
  loginApi,
  logoutApi,
  registerApi,
  setUnauthorizedHandler,
  updateApiKeyApi,
  updateProfileApi,
  updateProviderApi,
  updateUserSettingsApi,
} from '@/api/client';
import type {
  ApiKeyCreate,
  ApiKeyOut,
  ApiKeyUpdate,
  DiscoverModelsRequest,
  DiscoverModelsResponse,
  LoginRequest,
  ProfileUpdate,
  ProviderCreate,
  ProviderOut,
  ProviderUpdate,
  QuotaOut,
  RegisterRequest,
  UserOut,
  UserPreferencesOut,
  UserSettingsUpdate,
} from '@/types/api';
import { useUiStore } from './uiStore';

interface AuthState {
  user: UserOut | null;
  quota: QuotaOut | null;
  providers: ProviderOut[];
  apiKeys: ApiKeyOut[];
  initialized: boolean;
  loading: boolean;
  loadingProviders: boolean;
  error: string | null;

  hydrate: () => Promise<void>;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<void>;
  logout: () => Promise<void>;
  updateProfile: (payload: ProfileUpdate) => Promise<UserOut>;
  updateSettings: (payload: UserSettingsUpdate) => Promise<UserPreferencesOut>;
  refreshQuota: () => Promise<void>;
  refreshProviders: () => Promise<ProviderOut[]>;
  addProvider: (payload: ProviderCreate) => Promise<ProviderOut>;
  patchProvider: (providerId: string, payload: ProviderUpdate) => Promise<ProviderOut>;
  removeProvider: (providerId: string) => Promise<void>;
  discoverModels: (payload: DiscoverModelsRequest) => Promise<DiscoverModelsResponse>;

  /* Legacy aliases retained for transitional compatibility */
  refreshApiKeys: () => Promise<void>;
  addApiKey: (payload: ApiKeyCreate) => Promise<ApiKeyOut>;
  patchApiKey: (keyId: string, payload: ApiKeyUpdate) => Promise<ApiKeyOut>;
  removeApiKey: (keyId: string) => Promise<void>;
  clearError: () => void;
}

function syncUserThemePref(user: UserOut | null): void {
  const pref = user?.preferences?.theme;
  if (pref === 'light' || pref === 'dark' || pref === 'system') {
    // Respect explicit server-saved light/dark preference; if 'system' and user has no local override keep default light.
    if (pref === 'light' || pref === 'dark') {
      useUiStore.getState().setThemePreference(pref);
    }
  }
}

export const useAuthStore = create<AuthState>((set, get) => {
  setUnauthorizedHandler(() => {
    set({ user: null, quota: null, providers: [], apiKeys: [] });
  });

  return {
    user: null,
    quota: null,
    providers: [],
    apiKeys: [],
    initialized: false,
    loading: false,
    loadingProviders: false,
    error: null,

    hydrate: async () => {
      if (get().initialized || get().loading) return;
      set({ loading: true });
      try {
        const user = await getMeApi();
        syncUserThemePref(user);
        set({ user, initialized: true, loading: false, error: null });
        if (user) await Promise.allSettled([get().refreshQuota(), get().refreshProviders()]);
      } catch {
        set({
          user: null,
          quota: null,
          providers: [],
          apiKeys: [],
          initialized: true,
          loading: false,
        });
      }
    },

    login: async (payload) => {
      set({ loading: true, error: null });
      try {
        const res = await loginApi(payload);
        syncUserThemePref(res.user);
        set({ user: res.user, initialized: true, loading: false, error: null });
        await Promise.allSettled([get().refreshQuota(), get().refreshProviders()]);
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
        syncUserThemePref(res.user);
        set({ user: res.user, initialized: true, loading: false, error: null });
        await Promise.allSettled([get().refreshQuota(), get().refreshProviders()]);
      } catch (err) {
        const message = err instanceof Error ? err.message : '注册失败';
        set({ loading: false, error: message });
        throw err;
      }
    },

    logout: async () => {
      await logoutApi();
      set({ user: null, quota: null, providers: [], apiKeys: [], error: null });
    },

    updateProfile: async (payload) => {
      const updated = await updateProfileApi(payload);
      set({ user: updated });
      return updated;
    },

    updateSettings: async (payload) => {
      const prefs = await updateUserSettingsApi(payload);
      if (payload.theme) {
        useUiStore.getState().setThemePreference(payload.theme);
      }
      set((s) => ({
        user: s.user ? { ...s.user, preferences: prefs } : s.user,
      }));
      return prefs;
    },

    refreshQuota: async () => {
      try {
        const quota = await getQuotaApi();
        set({ quota });
      } catch {
        // Ignore transient quota poll error
      }
    },

    refreshProviders: async () => {
      set({ loadingProviders: true });
      try {
        const res = await listProvidersApi();
        set({ providers: res.providers, loadingProviders: false });
        return res.providers;
      } catch {
        set({ loadingProviders: false });
        return get().providers;
      }
    },

    addProvider: async (payload) => {
      const created = await createProviderApi(payload);
      await get().refreshProviders();
      return created;
    },

    patchProvider: async (providerId, payload) => {
      const updated = await updateProviderApi(providerId, payload);
      set((s) => ({
        providers: s.providers.map((p) => (p.id === providerId ? updated : p)),
      }));
      return updated;
    },

    removeProvider: async (providerId) => {
      await deleteProviderApi(providerId);
      set((s) => ({
        providers: s.providers.filter((p) => p.id !== providerId),
      }));
    },

    discoverModels: async (payload) => {
      return discoverProviderModelsApi(payload);
    },

    refreshApiKeys: async () => {
      try {
        const apiKeys = await listApiKeysApi();
        set({ apiKeys });
      } catch {
        // Ignore transient error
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
