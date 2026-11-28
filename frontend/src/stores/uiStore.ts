import { create } from 'zustand';
import type { ExecutionMode } from '@/types/api';
import type { InspectorTab, PreviewAnchor, ThemeMode } from '@/types/ui';

const THEME_STORAGE_KEY = 'reverie-theme';

function readInitialTheme(): ThemeMode {
  if (typeof document !== 'undefined') {
    const attr = document.documentElement.dataset.theme;
    if (attr === 'light' || attr === 'dark') return attr;
  }
  if (typeof window !== 'undefined') {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === 'light' || saved === 'dark') return saved;
    } catch {
      // Ignore storage access restrictions
    }
  }
  return 'dark';
}

function readInitialRightOpen(): boolean {
  if (typeof window === 'undefined') return true;
  return window.innerWidth >= 1440;
}

export interface ToastNotice {
  id: number;
  tone: 'info' | 'success' | 'error';
  text: string;
}

interface UiState {
  theme: ThemeMode;
  mode: ExecutionMode;
  leftWidth: number;
  leftOpen: boolean;
  rightWidth: number;
  rightOpen: boolean;
  inspectorTab: InspectorTab;
  inspectorPulse: boolean;
  byokModalOpen: boolean;
  newProjectModalOpen: boolean;
  kbModalOpen: boolean;
  previewAnchor: PreviewAnchor | null;
  dismissedErrorAuraSeq: number;
  goalCompletedAuraActive: boolean;
  composerFocusNonce: number;
  toolCollapseEpoch: number;
  toast: ToastNotice | null;

  setTheme: (theme: ThemeMode) => void;
  toggleTheme: () => void;
  setMode: (mode: ExecutionMode) => void;
  setLeftWidth: (width: number) => void;
  resetLeftWidth: () => void;
  toggleLeft: () => void;
  setRightWidth: (width: number) => void;
  resetRightWidth: () => void;
  setRightOpen: (open: boolean) => void;
  toggleRight: () => void;
  setInspectorTab: (tab: InspectorTab) => void;
  openInspectorTab: (tab: InspectorTab) => void;
  openFilePreview: (path: string, startLine?: number, endLine?: number) => void;
  clearPreviewAnchor: () => void;
  triggerInspectorPulse: () => void;
  setByokModalOpen: (open: boolean) => void;
  setNewProjectModalOpen: (open: boolean) => void;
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

export const useUiStore = create<UiState>((set, get) => ({
  theme: readInitialTheme(),
  mode: 'standard',
  leftWidth: 260,
  leftOpen: true,
  rightWidth: 420,
  rightOpen: readInitialRightOpen(),
  inspectorTab: 'prompt',
  inspectorPulse: false,
  byokModalOpen: false,
  newProjectModalOpen: false,
  kbModalOpen: false,
  previewAnchor: null,
  dismissedErrorAuraSeq: -1,
  goalCompletedAuraActive: false,
  composerFocusNonce: 0,
  toolCollapseEpoch: 0,
  toast: null,

  setTheme: (theme) => {
    if (typeof document !== 'undefined') {
      document.documentElement.dataset.theme = theme;
      document.documentElement.style.colorScheme = theme;
    }
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, theme);
      } catch {
        // Ignore storage errors
      }
    }
    set({ theme });
  },

  toggleTheme: () => {
    get().setTheme(get().theme === 'dark' ? 'light' : 'dark');
  },

  setMode: (mode) => {
    if (typeof document !== 'undefined') {
      document.documentElement.dataset.mode = mode;
    }
    set({ mode });
  },

  setLeftWidth: (width) => {
    const clamped = Math.max(210, Math.min(360, Math.round(width)));
    set({ leftWidth: clamped, leftOpen: true });
  },

  resetLeftWidth: () => set({ leftWidth: 260, leftOpen: true }),

  toggleLeft: () => set((s) => ({ leftOpen: !s.leftOpen })),

  setRightWidth: (width) => {
    const clamped = Math.max(340, Math.min(640, Math.round(width)));
    set({ rightWidth: clamped, rightOpen: true });
  },

  resetRightWidth: () => set({ rightWidth: 420, rightOpen: true }),

  setRightOpen: (open) => set({ rightOpen: open }),

  toggleRight: () => set((s) => ({ rightOpen: !s.rightOpen })),

  setInspectorTab: (tab) => set({ inspectorTab: tab }),

  openInspectorTab: (tab) => set({ rightOpen: true, inspectorTab: tab }),

  openFilePreview: (path, startLine, endLine) =>
    set({
      rightOpen: true,
      inspectorTab: 'files',
      previewAnchor: {
        path,
        startLine,
        endLine,
        token: Date.now(),
      },
    }),

  clearPreviewAnchor: () => set({ previewAnchor: null }),

  triggerInspectorPulse: () => {
    if (pulseTimer) clearTimeout(pulseTimer);
    set({ inspectorPulse: true });
    pulseTimer = setTimeout(() => set({ inspectorPulse: false }), 1600);
  },

  setByokModalOpen: (open) => set({ byokModalOpen: open }),
  setNewProjectModalOpen: (open) => set({ newProjectModalOpen: open }),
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
