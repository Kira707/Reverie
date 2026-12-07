import { create } from 'zustand';
import type { ExecutionMode, ThemePreference } from '@/types/api';
import type {
  InspectorTab,
  PreviewAnchor,
  RightPaneTab,
  SettingsSection,
  ThemeMode,
} from '@/types/ui';

const THEME_PREF_KEY = 'reverie-theme-pref';
const WORD_WRAP_KEY = 'reverie-word-wrap';
const DEFAULT_PROJECT_SCOPE = '__default__';

function resolveEffectiveTheme(pref: ThemePreference): ThemeMode {
  if (pref === 'dark') return 'dark';
  if (pref === 'light') return 'light';
  if (typeof window !== 'undefined' && window.matchMedia) {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return 'light';
}

function readInitialThemePref(): ThemePreference {
  if (typeof window !== 'undefined') {
    try {
      const saved = window.localStorage.getItem(THEME_PREF_KEY);
      if (saved === 'light' || saved === 'dark' || saved === 'system') {
        return saved;
      }
    } catch {
      // Ignore storage access errors
    }
  }
  return 'light';
}

function readInitialWordWrap(): boolean {
  if (typeof window !== 'undefined') {
    try {
      return window.localStorage.getItem(WORD_WRAP_KEY) === 'true';
    } catch {
      // Ignore storage access errors
    }
  }
  return false;
}

function applyThemeToDom(effective: ThemeMode, pref: ThemePreference): void {
  if (typeof document !== 'undefined') {
    document.documentElement.dataset.theme = effective;
    document.documentElement.style.colorScheme = effective;
  }
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(THEME_PREF_KEY, pref);
    } catch {
      // Ignore storage access errors
    }
  }
}

export interface ToastNotice {
  id: number;
  tone: 'info' | 'success' | 'error';
  text: string;
}

interface UiState {
  themePreference: ThemePreference;
  theme: ThemeMode;
  mode: ExecutionMode;
  modeRevision: number;
  wordWrap: boolean;

  leftWidth: number;
  leftOpen: boolean;
  rightWidth: number;
  /** V2 default: right sidebar starts hidden (two-pane default). */
  rightOpen: boolean;
  rightFullscreen: boolean;
  rightFileTreeOpen: boolean;

  /** Per-project isolated right-pane tab state (USR-15). */
  activeTabProjectId: string;
  rightTabsByProject: Record<string, RightPaneTab[]>;
  activeRightTabIdByProject: Record<string, string | null>;
  /** Convenience mirrors of the currently active project's tabs for legacy readers. */
  rightTabs: RightPaneTab[];
  activeRightTabId: string | null;

  /** Modals & popovers */
  settingsModalOpen: boolean;
  settingsSection: SettingsSection;
  globalSearchOpen: boolean;
  newProjectModalOpen: boolean;

  /** Legacy compatibility fields kept during transition */
  inspectorTab: InspectorTab;
  inspectorPulse: boolean;
  byokModalOpen: boolean;
  kbModalOpen: boolean;

  previewAnchor: PreviewAnchor | null;
  dismissedErrorAuraSeq: number;
  goalCompletedAuraActive: boolean;
  composerFocusNonce: number;
  toolCollapseEpoch: number;
  toast: ToastNotice | null;

  setThemePreference: (pref: ThemePreference) => void;
  setTheme: (theme: ThemeMode) => void;
  toggleTheme: () => void;
  setMode: (mode: ExecutionMode) => void;
  syncMode: (mode: ExecutionMode) => void;
  setWordWrap: (wrap: boolean) => void;
  toggleWordWrap: () => void;

  setLeftWidth: (width: number) => void;
  resetLeftWidth: () => void;
  setLeftOpen: (open: boolean) => void;
  toggleLeft: () => void;

  setRightWidth: (width: number) => void;
  resetRightWidth: () => void;
  setRightOpen: (open: boolean) => void;
  toggleRight: () => void;
  setRightFullscreen: (full: boolean) => void;
  toggleRightFullscreen: () => void;
  setRightFileTreeOpen: (open: boolean) => void;
  toggleRightFileTree: () => void;

  setActiveTabProject: (projectId: string | null) => void;
  clearProjectTabs: (projectId: string) => void;
  openFileTab: (path: string, startLine?: number, endLine?: number, projectId?: string | null, page?: number) => void;
  openExtensionsTab: (projectId?: string | null) => void;
  openTraceTab: (turnIndex?: number, projectId?: string | null) => void;
  openLauncherTab: (projectId?: string | null) => void;
  replaceLauncherTab: (
    launcherTabId: string,
    target: 'workspace' | 'extensions' | 'trace',
    projectId?: string | null,
  ) => void;
  reorderRightTabs: (fromIndex: number, toIndex: number, projectId?: string | null) => void;
  setActiveRightTab: (tabId: string, projectId?: string | null) => void;
  closeRightTab: (tabId: string, projectId?: string | null) => void;
  renameOpenFileTab: (oldPath: string, newPath: string, projectId?: string | null) => void;
  closeDeletedFileTab: (deletedPath: string, projectId?: string | null) => void;

  openSettings: (section?: SettingsSection) => void;
  closeSettings: () => void;
  setSettingsSection: (section: SettingsSection) => void;
  setGlobalSearchOpen: (open: boolean) => void;
  setNewProjectModalOpen: (open: boolean) => void;

  /** Legacy helpers kept for transitional compatibility */
  setInspectorTab: (tab: InspectorTab) => void;
  openInspectorTab: (tab: InspectorTab) => void;
  openFilePreview: (path: string, startLine?: number, endLine?: number) => void;
  clearPreviewAnchor: () => void;
  triggerInspectorPulse: () => void;
  setByokModalOpen: (open: boolean) => void;
  setKbModalOpen: (open: boolean) => void;

  dismissErrorAura: (seq: number) => void;
  triggerGoalCompletedAura: () => void;
  requestComposerFocus: () => void;
  collapseAllTools: () => void;
  showToast: (text: string, tone?: 'info' | 'success' | 'error') => void;
  clearToast: () => void;
}

let toastTimer: ReturnType<typeof setTimeout> | null = null;
let pulseTimer: ReturnType<typeof setTimeout> | null = null;
let goalAuraTimer: ReturnType<typeof setTimeout> | null = null;
let launcherSeq = 1;

export const defaultRightLauncher: RightPaneTab = {
  id: 'launcher:default',
  kind: 'launcher',
  title: '新标签页',
};
const defaultRightTabs = [defaultRightLauncher];

export function rightTabsOrLauncher(tabs?: RightPaneTab[]): RightPaneTab[] {
  return tabs?.length ? tabs : defaultRightTabs;
}

function basename(filePath: string): string {
  const parts = filePath.split('/').filter(Boolean);
  return parts[parts.length - 1] ?? filePath;
}

function resolveScope(
  explicitProjectId: string | null | undefined,
  activeTabProjectId: string,
): string {
  if (typeof explicitProjectId === 'string' && explicitProjectId.length > 0) {
    return explicitProjectId;
  }
  return activeTabProjectId || DEFAULT_PROJECT_SCOPE;
}

function updateProjectTabState(
  state: UiState,
  scope: string,
  nextTabs: RightPaneTab[],
  nextActiveId: string | null,
): Pick<
  UiState,
  'rightTabsByProject' | 'activeRightTabIdByProject' | 'rightTabs' | 'activeRightTabId'
> {
  const rightTabsByProject = {
    ...state.rightTabsByProject,
    [scope]: nextTabs,
  };
  const activeRightTabIdByProject = {
    ...state.activeRightTabIdByProject,
    [scope]: nextActiveId,
  };
  const isCurrentScope = scope === state.activeTabProjectId;
  return {
    rightTabsByProject,
    activeRightTabIdByProject,
    rightTabs: isCurrentScope ? nextTabs : state.rightTabs,
    activeRightTabId: isCurrentScope ? nextActiveId : state.activeRightTabId,
  };
}

const initialPref = readInitialThemePref();
const initialEffective = resolveEffectiveTheme(initialPref);

export const useUiStore = create<UiState>((set, get) => ({
  themePreference: initialPref,
  theme: initialEffective,
  mode: 'standard',
  modeRevision: 0,
  wordWrap: readInitialWordWrap(),

  leftWidth: 260,
  leftOpen: true,
  rightWidth: 560,
  rightOpen: false,
  rightFullscreen: false,
  rightFileTreeOpen: true,

  activeTabProjectId: DEFAULT_PROJECT_SCOPE,
  rightTabsByProject: {},
  activeRightTabIdByProject: {},
  rightTabs: [],
  activeRightTabId: null,

  settingsModalOpen: false,
  settingsSection: 'general',
  globalSearchOpen: false,
  newProjectModalOpen: false,

  inspectorTab: 'files',
  inspectorPulse: false,
  byokModalOpen: false,
  kbModalOpen: false,

  previewAnchor: null,
  dismissedErrorAuraSeq: -1,
  goalCompletedAuraActive: false,
  composerFocusNonce: 0,
  toolCollapseEpoch: 0,
  toast: null,

  setThemePreference: (pref) => {
    const effective = resolveEffectiveTheme(pref);
    applyThemeToDom(effective, pref);
    set({ themePreference: pref, theme: effective });
  },

  setTheme: (theme) => {
    applyThemeToDom(theme, theme);
    set({ themePreference: theme, theme });
  },

  toggleTheme: () => {
    const next: ThemeMode = get().theme === 'dark' ? 'light' : 'dark';
    get().setTheme(next);
  },

  setMode: (mode) => {
    set((state) => ({ modeRevision: state.modeRevision + 1 }));
    get().syncMode(mode);
  },

  syncMode: (mode) => {
    if (typeof document !== 'undefined') {
      document.documentElement.dataset.mode = mode;
    }
    set({ mode });
  },

  setWordWrap: (wrap) => {
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(WORD_WRAP_KEY, String(wrap));
      } catch {
        // Ignore storage access errors
      }
    }
    set({ wordWrap: wrap });
  },

  toggleWordWrap: () => {
    get().setWordWrap(!get().wordWrap);
  },

  setLeftWidth: (width) => {
    const clamped = Math.max(220, Math.min(340, Math.round(width)));
    set({ leftWidth: clamped, leftOpen: true });
  },

  resetLeftWidth: () => set({ leftWidth: 260, leftOpen: true }),
  setLeftOpen: (open) => set({ leftOpen: open }),
  toggleLeft: () => set((s) => ({ leftOpen: !s.leftOpen })),

  setRightWidth: (width) => {
    const clamped = Math.max(380, Math.min(960, Math.round(width)));
    set({ rightWidth: clamped, rightOpen: true });
  },

  resetRightWidth: () => set({ rightWidth: 560, rightOpen: true }),

  setRightOpen: (open) =>
    set((s) => ({
      rightOpen: open,
      rightFullscreen: open ? s.rightFullscreen : false,
    })),

  toggleRight: () =>
    set((s) => {
      const next = !s.rightOpen;
      return {
        rightOpen: next,
        rightFullscreen: next ? s.rightFullscreen : false,
      };
    }),

  setRightFullscreen: (full) => set({ rightFullscreen: full, rightOpen: true }),
  toggleRightFullscreen: () =>
    set((s) => ({ rightFullscreen: !s.rightFullscreen, rightOpen: true })),

  setRightFileTreeOpen: (open) => set({ rightFileTreeOpen: open }),
  toggleRightFileTree: () => set((s) => ({ rightFileTreeOpen: !s.rightFileTreeOpen })),

  setActiveTabProject: (projectId) => {
    const scope = projectId || DEFAULT_PROJECT_SCOPE;
    set((s) => {
      if (s.activeTabProjectId === scope) return s;
      const tabs = s.rightTabsByProject[scope] ?? [];
      const activeId = s.activeRightTabIdByProject[scope] ?? tabs[tabs.length - 1]?.id ?? null;
      return {
        activeTabProjectId: scope,
        rightTabs: tabs,
        activeRightTabId: activeId,
      };
    });
  },

  clearProjectTabs: (projectId) =>
    set((s) => {
      const nextByProject = { ...s.rightTabsByProject };
      const nextActiveByProject = { ...s.activeRightTabIdByProject };
      delete nextByProject[projectId];
      delete nextActiveByProject[projectId];
      const isCurrent = s.activeTabProjectId === projectId;
      return {
        rightTabsByProject: nextByProject,
        activeRightTabIdByProject: nextActiveByProject,
        rightTabs: isCurrent ? [] : s.rightTabs,
        activeRightTabId: isCurrent ? null : s.activeRightTabId,
      };
    }),

  openFileTab: (path, startLine, endLine, projectId, page) => {
    const id = `file:${path}`;
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const exists = currentTabs.some((t) => t.id === id);
      const nextTab: RightPaneTab = {
        id,
        kind: 'file',
        title: basename(path),
        filePath: path,
        startLine,
        endLine,
      };
      const nextTabs = exists
        ? currentTabs.map((t) => (t.id === id ? { ...t, startLine, endLine } : t))
        : [...currentTabs, nextTab];
      return {
        rightOpen: true,
        inspectorTab: 'files',
        previewAnchor: { path, startLine, endLine, page, token: (s.previewAnchor?.token ?? 0) + 1 },
        ...updateProjectTabState(s, scope, nextTabs, id),
      };
    });
  },

  openExtensionsTab: (projectId) => {
    const id = 'special:extensions';
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const exists = currentTabs.some((t) => t.id === id);
      const nextTabs = exists
        ? currentTabs
        : [
            ...currentTabs,
            {
              id,
              kind: 'extensions' as const,
              title: '技能与扩展',
            },
          ];
      return {
        rightOpen: true,
        inspectorTab: 'skills',
        ...updateProjectTabState(s, scope, nextTabs, id),
      };
    });
  },

  openTraceTab: (turnIndex, projectId) => {
    const id = 'special:trace';
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const exists = currentTabs.some((t) => t.id === id);
      const nextTabs = exists
        ? currentTabs.map((t) => (t.id === id ? { ...t, turnIndex } : t))
        : [
            ...currentTabs,
            {
              id,
              kind: 'trace' as const,
              title: '请求明细',
              turnIndex,
            },
          ];
      return {
        rightOpen: true,
        inspectorTab: 'prompt',
        ...updateProjectTabState(s, scope, nextTabs, id),
      };
    });
  },

  openLauncherTab: (projectId) => {
    const id = `launcher:${Date.now()}-${launcherSeq++}`;
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const nextTabs: RightPaneTab[] = [
        ...currentTabs,
        {
          id,
          kind: 'launcher',
          title: '新标签页',
        },
      ];
      return {
        rightOpen: true,
        ...updateProjectTabState(s, scope, nextTabs, id),
      };
    });
  },

  replaceLauncherTab: (launcherTabId, target, projectId) => {
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = rightTabsOrLauncher(s.rightTabsByProject[scope]);
      if (!currentTabs.some((tab) => tab.id === launcherTabId && tab.kind === 'launcher')) return s;
      const titles = { workspace: '工作区文件', extensions: '技能与扩展', trace: '请求明细' };
      const targetId = `special:${target}`;
      const targetTab: RightPaneTab = { id: targetId, kind: target, title: titles[target] };

      const alreadyExists = currentTabs.some((t) => t.id === targetId);
      const nextTabs = alreadyExists
        ? currentTabs.filter((t) => t.id !== launcherTabId)
        : currentTabs.map((t) => (t.id === launcherTabId ? targetTab : t));

      return {
        rightOpen: true,
        rightFileTreeOpen: target === 'workspace' || s.rightFileTreeOpen,
        inspectorTab: target === 'workspace' ? 'files' : target === 'extensions' ? 'skills' : 'prompt',
        ...updateProjectTabState(s, scope, nextTabs, targetId),
      };
    });
  },

  reorderRightTabs: (fromIndex, toIndex, projectId) =>
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      if (
        fromIndex === toIndex ||
        fromIndex < 0 ||
        toIndex < 0 ||
        fromIndex >= currentTabs.length ||
        toIndex >= currentTabs.length
      ) {
        return s;
      }
      const nextTabs = [...currentTabs];
      const [moved] = nextTabs.splice(fromIndex, 1);
      if (!moved) return s;
      nextTabs.splice(toIndex, 0, moved);
      const activeId = s.activeRightTabIdByProject[scope] ?? null;
      return updateProjectTabState(s, scope, nextTabs, activeId);
    }),

  setActiveRightTab: (tabId, projectId) =>
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      return {
        rightOpen: true,
        rightFileTreeOpen: tabId === 'special:workspace' || s.rightFileTreeOpen,
        ...updateProjectTabState(s, scope, currentTabs, tabId),
      };
    }),

  closeRightTab: (tabId, projectId) =>
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const idx = currentTabs.findIndex((t) => t.id === tabId);
      if (idx === -1) return s;
      const nextTabs = currentTabs.filter((t) => t.id !== tabId);
      let nextActive = s.activeRightTabIdByProject[scope] ?? null;
      if (nextActive === tabId) {
        nextActive = nextTabs[Math.min(idx, nextTabs.length - 1)]?.id ?? null;
      }
      return updateProjectTabState(s, scope, nextTabs, nextActive);
    }),

  renameOpenFileTab: (oldPath, newPath, projectId) =>
    set((s) => {
      const scope = resolveScope(projectId, s.activeTabProjectId);
      const currentTabs = s.rightTabsByProject[scope] ?? [];
      const oldId = `file:${oldPath}`;
      const newId = `file:${newPath}`;
      const nextTabs = currentTabs.map((t) =>
        t.id === oldId
          ? { ...t, id: newId, title: basename(newPath), filePath: newPath }
          : t,
      );
      const currentActive = s.activeRightTabIdByProject[scope] ?? null;
      const nextActive = currentActive === oldId ? newId : currentActive;
      return updateProjectTabState(s, scope, nextTabs, nextActive);
    }),

  closeDeletedFileTab: (deletedPath, projectId) => {
    const scope = resolveScope(projectId, get().activeTabProjectId);
    const id = `file:${deletedPath}`;
    const tabs = get().rightTabsByProject[scope] ?? [];
    if (tabs.some((t) => t.id === id)) {
      get().closeRightTab(id, scope);
    }
  },

  openSettings: (section = 'general') =>
    set({ settingsModalOpen: true, settingsSection: section, byokModalOpen: true }),

  closeSettings: () => set({ settingsModalOpen: false, byokModalOpen: false }),

  setSettingsSection: (section) => set({ settingsSection: section }),
  setGlobalSearchOpen: (open) => set({ globalSearchOpen: open }),
  setNewProjectModalOpen: (open) => set({ newProjectModalOpen: open }),

  setInspectorTab: (tab) => {
    if (tab === 'skills') {
      get().openExtensionsTab();
    } else if (tab === 'prompt') {
      get().openTraceTab();
    } else {
      set({ inspectorTab: tab });
    }
  },

  openInspectorTab: (tab) => {
    if (tab === 'skills') {
      get().openExtensionsTab();
    } else if (tab === 'prompt') {
      get().openTraceTab();
    } else {
      set({ rightOpen: true, inspectorTab: tab });
    }
  },

  openFilePreview: (path, startLine, endLine) => {
    get().openFileTab(path, startLine, endLine);
  },

  clearPreviewAnchor: () => set({ previewAnchor: null }),

  triggerInspectorPulse: () => {
    if (pulseTimer) clearTimeout(pulseTimer);
    set({ inspectorPulse: true });
    pulseTimer = setTimeout(() => set({ inspectorPulse: false }), 1600);
  },

  setByokModalOpen: (open) =>
    set({
      byokModalOpen: open,
      settingsModalOpen: open,
      settingsSection: open ? 'providers' : get().settingsSection,
    }),

  setKbModalOpen: (open) => set({ kbModalOpen: open }),

  dismissErrorAura: (seq) => set({ dismissedErrorAuraSeq: seq }),

  triggerGoalCompletedAura: () => {
    if (goalAuraTimer) clearTimeout(goalAuraTimer);
    set({ goalCompletedAuraActive: true });
    goalAuraTimer = setTimeout(() => set({ goalCompletedAuraActive: false }), 4000);
  },

  requestComposerFocus: () => set((s) => ({ composerFocusNonce: s.composerFocusNonce + 1 })),
  collapseAllTools: () => set((s) => ({ toolCollapseEpoch: s.toolCollapseEpoch + 1 })),

  showToast: (text, tone = 'info') => {
    if (toastTimer) clearTimeout(toastTimer);
    set({ toast: { id: Date.now(), tone, text } });
    toastTimer = setTimeout(() => set({ toast: null }), 3200);
  },

  clearToast: () => {
    if (toastTimer) clearTimeout(toastTimer);
    set({ toast: null });
  },
}));
