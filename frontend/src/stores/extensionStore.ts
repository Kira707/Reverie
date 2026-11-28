import { create } from 'zustand';
import {
  createLorebookExtensionApi,
  createMcpExtensionApi,
  createPresetExtensionApi,
  createSkillExtensionApi,
  deleteLorebookExtensionApi,
  deleteMcpExtensionApi,
  deletePresetExtensionApi,
  deleteSkillExtensionApi,
  getExtensionsOverviewApi,
  updateLorebookExtensionApi,
  updateMcpExtensionApi,
  updatePresetExtensionApi,
  updateSkillExtensionApi,
} from '@/api/client';
import type {
  ExtensionTokenEstimateOut,
  LorebookExtensionCreate,
  LorebookExtensionOut,
  LorebookExtensionUpdate,
  McpExtensionCreate,
  McpExtensionOut,
  McpExtensionUpdate,
  PresetExtensionCreate,
  PresetExtensionOut,
  PresetExtensionUpdate,
  SkillExtensionCreate,
  SkillExtensionOut,
  SkillExtensionUpdate,
} from '@/types/api';

interface ExtensionState {
  skills: SkillExtensionOut[];
  mcps: McpExtensionOut[];
  presets: PresetExtensionOut[];
  lorebooks: LorebookExtensionOut[];
  tokenEstimate: ExtensionTokenEstimateOut;
  loading: boolean;
  error: string | null;

  fetchOverview: () => Promise<void>;

  createSkill: (payload: SkillExtensionCreate) => Promise<SkillExtensionOut>;
  updateSkill: (skillId: string, payload: SkillExtensionUpdate) => Promise<SkillExtensionOut>;
  deleteSkill: (skillId: string) => Promise<void>;

  createMcp: (payload: McpExtensionCreate) => Promise<McpExtensionOut>;
  updateMcp: (mcpId: string, payload: McpExtensionUpdate) => Promise<McpExtensionOut>;
  deleteMcp: (mcpId: string) => Promise<void>;

  createPreset: (payload: PresetExtensionCreate) => Promise<PresetExtensionOut>;
  updatePreset: (presetId: string, payload: PresetExtensionUpdate) => Promise<PresetExtensionOut>;
  deletePreset: (presetId: string) => Promise<void>;

  createLorebook: (payload: LorebookExtensionCreate) => Promise<LorebookExtensionOut>;
  updateLorebook: (
    lorebookId: string,
    payload: LorebookExtensionUpdate,
  ) => Promise<LorebookExtensionOut>;
  deleteLorebook: (lorebookId: string) => Promise<void>;

  reset: () => void;
}

const EMPTY_TOKEN_ESTIMATE: ExtensionTokenEstimateOut = {
  total_auto_injected_tokens: 0,
  skill_auto_tokens: 0,
  lorebook_auto_tokens: 0,
  items: [],
};

export const useExtensionStore = create<ExtensionState>((set, get) => ({
  skills: [],
  mcps: [],
  presets: [],
  lorebooks: [],
  tokenEstimate: EMPTY_TOKEN_ESTIMATE,
  loading: false,
  error: null,

  fetchOverview: async () => {
    set({ loading: true, error: null });
    try {
      const res = await getExtensionsOverviewApi();
      set({
        skills: res.skills,
        mcps: res.mcps,
        presets: res.presets,
        lorebooks: res.lorebooks,
        tokenEstimate: res.token_estimate,
        loading: false,
      });
    } catch (err) {
      set({
        loading: false,
        error: err instanceof Error ? err.message : '加载扩展配置失败',
      });
    }
  },

  createSkill: async (payload) => {
    const created = await createSkillExtensionApi(payload);
    await get().fetchOverview();
    return created;
  },

  updateSkill: async (skillId, payload) => {
    const updated = await updateSkillExtensionApi(skillId, payload);
    await get().fetchOverview();
    return updated;
  },

  deleteSkill: async (skillId) => {
    await deleteSkillExtensionApi(skillId);
    await get().fetchOverview();
  },

  createMcp: async (payload) => {
    const created = await createMcpExtensionApi(payload);
    await get().fetchOverview();
    return created;
  },

  updateMcp: async (mcpId, payload) => {
    const updated = await updateMcpExtensionApi(mcpId, payload);
    await get().fetchOverview();
    return updated;
  },

  deleteMcp: async (mcpId) => {
    await deleteMcpExtensionApi(mcpId);
    await get().fetchOverview();
  },

  createPreset: async (payload) => {
    const created = await createPresetExtensionApi(payload);
    await get().fetchOverview();
    return created;
  },

  updatePreset: async (presetId, payload) => {
    const updated = await updatePresetExtensionApi(presetId, payload);
    await get().fetchOverview();
    return updated;
  },

  deletePreset: async (presetId) => {
    await deletePresetExtensionApi(presetId);
    await get().fetchOverview();
  },

  createLorebook: async (payload) => {
    const created = await createLorebookExtensionApi(payload);
    await get().fetchOverview();
    return created;
  },

  updateLorebook: async (lorebookId, payload) => {
    const updated = await updateLorebookExtensionApi(lorebookId, payload);
    await get().fetchOverview();
    return updated;
  },

  deleteLorebook: async (lorebookId) => {
    await deleteLorebookExtensionApi(lorebookId);
    await get().fetchOverview();
  },

  reset: () =>
    set({
      skills: [],
      mcps: [],
      presets: [],
      lorebooks: [],
      tokenEstimate: EMPTY_TOKEN_ESTIMATE,
      loading: false,
      error: null,
    }),
}));
