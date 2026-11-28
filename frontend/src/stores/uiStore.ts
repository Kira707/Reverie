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

  leftWidth: number;
  leftOpen: boolean;
  rightWidth: number;
  /** V2 default: right sidebar starts hidden (two-pane default). */
  rightOpen: boolean;
  rightFullscreen: boolean;
  rightFileTreeOpen: boolean;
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

  openFileTab: (path: string, startLine?: number, endLine?: number) => void;
  openExtensionsTab: () => void;
  openTraceTab: (turnIndex?: number) => void;
  setActiveRightTab: (tabId: string) => void;
  closeRightTab: (tabId: string) => void;
  renameOpenFileTab: (oldPath: string, newPath: string) => void;
  closeDeletedFileTab: (deletedPath: string) => void;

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

function basename(filePath: string): string {
  const parts = filePath.split('/').filter(Boolean);
  return parts[parts.length - 1] ?? filePath;
}

const initialPref = readInitialThemePref();
const initialEffective = resolveEffectiveTheme(initialPref);

export const useUiStore = create<UiState>((set, get) => ({
  themePreference: initialPref,
  theme: initialEffective,
  mode: 'standard',

  leftWidth: 260,
  leftOpen: true,
  rightWidth: 560,
  rightOpen: false,
  rightFullscreen: false,
  rightFileTreeOpen: true,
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
    if (typeof document !== 'undefined') {
      document.documentElement.dataset.mode = mode;
    }
    set({ mode });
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

  openFileTab: (path, startLine, endLine) => {
    const id = `file:${path}`;
    set((s) => {
      const exists = s.rightTabs.some((t) => t.id === id);
      const nextTab: RightPaneTab = {
        id,
        kind: 'file',
        title: basename(path),
        filePath: path,
        startLine,
        endLine,
      };
      const nextTabs = exists
        ? s.rightTabs.map((t) => (t.id === id ? { ...t, startLine, endLine } : t))
        : [...s.rightTabs, nextTab];
      return {
        rightOpen: true,
        rightTabs: nextTabs,
        activeRightTabId: id,
        inspectorTab: 'files',
        previewAnchor: { path, startLine, endLine, token: Date.now() },
      };
    });
  },

  openExtensionsTab: () => {
    const id = 'special:extensions';
    set((s) => {
      const exists = s.rightTabs.some((t) => t.id === id);
      const nextTabs = exists
        ? s.rightTabs
        : [
            ...s.rightTabs,
            {
              id,
              kind: 'extensions' as const,
              title: '技能与扩展',
            },
          ];
      return {
        rightOpen: true,
        rightTabs: nextTabs,
        activeRightTabId: id,
        inspectorTab: 'skills',
      };
    });
  },

  openTraceTab: (turnIndex) => {
    const id = 'special:trace';
    set((s) => {
      const exists = s.rightTabs.some((t) => t.id === id);
      const nextTabs = exists
        ? s.rightTabs.map((t) => (t.id === id ? { ...t, turnIndex } : t))
        : [
            ...s.rightTabs,
            {
              id,
              kind: 'trace' as const,
              title: '请求明细',
              turnIndex,
            },
          ];
      return {
        rightOpen: true,
        rightTabs: nextTabs,
        activeRightTabId: id,
        inspectorTab: 'prompt',
      };
    });
  },

  setActiveRightTab: (tabId) => set({ activeRightTabId: tabId, rightOpen: true }),

  closeRightTab: (tabId) =>
    set((s) => {
      const idx = s.rightTabs.findIndex((t) => t.id === tabId);
      if (idx === -1) return s;
      const nextTabs = s.rightTabs.filter((t) => t.id !== tabId);
      let nextActive = s.activeRightTabId;
      if (s.activeRightTabId === tabId) {
        nextActive =
          nextTabs[Math.min(idx, nextTabs.length - 1)]?.id ?? null;
      }
      return {
        rightTabs: nextTabs,
        activeRightTabId: nextActive,
      };
    }),

  renameOpenFileTab: (oldPath, newPath) =>
    set((s) => {
      const oldId = `file:${oldPath}`;
      const newId = `file:${newPath}`;
      const nextTabs = s.rightTabs.map((t) =>
        t.id === oldId
          ? { ...t, id: newId, title: basename(newPath), filePath: newPath }
          : t,
      );
      return {
        rightTabs: nextTabs,
        activeRightTabId: s.activeRightTabId === oldId ? newId : s.activeRightTabId,
      };
    }),

  closeDeletedFileTab: (deletedPath) => {
    const id = `file:${deletedPath}`;
    if (get().rightTabs.some((t) => t.id === id)) {
      get().closeRightTab(id);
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
