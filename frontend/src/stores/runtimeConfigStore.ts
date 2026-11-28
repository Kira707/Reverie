import { create } from 'zustand';
import {
  createRuntimeConfigApi,
  deleteRuntimeConfigApi,
  listRuntimeConfigsApi,
  listRuntimeSkillsApi,
  updateRuntimeConfigApi,
} from '@/api/client';
import type {
  RuntimeConfigCreate,
  RuntimeConfigOut,
  RuntimeConfigUpdate,
  SkillDiagnosticOut,
  SkillItemOut,
} from '@/types/api';

export type SkillsInjectionMode = 'pull' | 'auto';

interface RuntimeConfigState {
  skills: SkillItemOut[];
  diagnostics: SkillDiagnosticOut[];
  configs: RuntimeConfigOut[];
  skillsMode: SkillsInjectionMode;
  selectedPresetId: string | null;
  loadingSkills: boolean;
  loadingConfigs: boolean;

  setSkillsMode: (mode: SkillsInjectionMode) => void;
  setSelectedPresetId: (presetId: string | null) => void;
  fetchSkills: () => Promise<void>;
  fetchConfigs: () => Promise<void>;
  createConfig: (payload: RuntimeConfigCreate) => Promise<RuntimeConfigOut>;
  updateConfig: (configId: string, payload: RuntimeConfigUpdate) => Promise<RuntimeConfigOut>;
  deleteConfig: (configId: string) => Promise<void>;
  reset: () => void;
}

export const useRuntimeConfigStore = create<RuntimeConfigState>((set) => ({
  skills: [],
  diagnostics: [],
  configs: [],
  skillsMode: 'auto',
  selectedPresetId: null,
  loadingSkills: false,
  loadingConfigs: false,

  setSkillsMode: (skillsMode) => set({ skillsMode }),
  setSelectedPresetId: (selectedPresetId) => set({ selectedPresetId }),

  fetchSkills: async () => {
    set({ loadingSkills: true });
    try {
      const res = await listRuntimeSkillsApi();
      set({
        skills: res.skills,
        diagnostics: res.diagnostics,
        loadingSkills: false,
      });
    } catch {
      set({ loadingSkills: false });
    }
  },

  fetchConfigs: async () => {
    set({ loadingConfigs: true });
    try {
      const configs = await listRuntimeConfigsApi();
      set({ configs, loadingConfigs: false });
    } catch {
      set({ loadingConfigs: false });
    }
  },

  createConfig: async (payload) => {
    const created = await createRuntimeConfigApi(payload);
    set((s) => ({ configs: [created, ...s.configs] }));
    return created;
  },

  updateConfig: async (configId, payload) => {
    const updated = await updateRuntimeConfigApi(configId, payload);
    set((s) => ({
      configs: s.configs.map((c) => (c.id === configId ? updated : c)),
    }));
    return updated;
  },

  deleteConfig: async (configId) => {
    await deleteRuntimeConfigApi(configId);
    set((s) => ({
      configs: s.configs.filter((c) => c.id !== configId),
      selectedPresetId: s.selectedPresetId === configId ? null : s.selectedPresetId,
    }));
  },

  reset: () =>
    set({
      skills: [],
      diagnostics: [],
      configs: [],
      selectedPresetId: null,
      loadingSkills: false,
      loadingConfigs: false,
    }),
}));
