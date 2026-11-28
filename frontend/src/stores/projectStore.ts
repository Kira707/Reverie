import { create } from 'zustand';
import {
  createProjectApi,
  createProjectFileOrDirApi,
  deleteProjectApi,
  deleteProjectFileApi,
  getProjectTreeApi,
  indexProjectKbApi,
  listProjectFilesApi,
  renameProjectFileOrDirApi,
  searchProjectKbApi,
  updateProjectApi,
  uploadProjectFileApi,
} from '@/api/client';
import type {
  CitationOut,
  FileEntry,
  FileTreeNode,
  KBIndexResponse,
  ProjectCreate,
  ProjectOut,
  ProjectUpdate,
  ProjectWithSessionsOut,
  SessionOut,
  UploadResponse,
} from '@/types/api';
import { useUiStore } from './uiStore';

interface ProjectState {
  projectTree: ProjectWithSessionsOut[];
  projects: ProjectOut[];
  activeProjectId: string | null;
  expandedProjectIds: Record<string, boolean>;
  fileTreeByProject: Record<string, FileTreeNode[]>;
  filesByProject: Record<string, FileEntry[]>;
  loading: boolean;
  error: string | null;

  /* Legacy KB state retained temporarily until Step 4 cleanup */
  indexingKb: boolean;
  lastKbIndex: KBIndexResponse | null;
  kbSearching: boolean;
  kbSearchResults: CitationOut[];
  kbCitationsCache: Record<string, CitationOut>;

  fetchProjectTree: (preferredProjectId?: string | null) => Promise<ProjectWithSessionsOut[]>;
  fetchProjects: (preferredProjectId?: string | null) => Promise<ProjectOut[]>;
  selectProject: (projectId: string | null) => void;
  toggleProjectExpanded: (projectId: string) => void;
  expandProject: (projectId: string) => void;
  createProject: (payload: ProjectCreate) => Promise<ProjectOut>;
  updateProject: (projectId: string, payload: ProjectUpdate) => Promise<ProjectOut>;
  deleteProject: (projectId: string) => Promise<void>;
  upsertSessionInTree: (session: SessionOut) => void;
  removeSessionFromTree: (sessionId: string) => void;

  fetchFiles: (projectId: string) => Promise<FileEntry[]>;
  uploadFile: (
    projectId: string,
    file: File,
    awaitParse?: boolean,
    relPath?: string,
  ) => Promise<UploadResponse>;
  createFileOrDir: (
    projectId: string,
    path: string,
    isDir: boolean,
    content?: string,
  ) => Promise<FileEntry>;
  renameFileOrDir: (
    projectId: string,
    oldPath: string,
    newPath: string,
  ) => Promise<FileEntry>;
  deleteFile: (projectId: string, filePath: string) => Promise<void>;

  indexProjectKb: (projectId: string) => Promise<KBIndexResponse>;
  searchProjectKb: (projectId: string, query: string, topK?: number) => Promise<CitationOut[]>;
  reset: () => void;
}

function sortSessionsForTree(list: SessionOut[]): SessionOut[] {
  return [...list].sort((a, b) => {
    if (a.is_pinned !== b.is_pinned) return a.is_pinned ? -1 : 1;
    return new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime();
  });
}

export const useProjectStore = create<ProjectState>((set, get) => ({
  projectTree: [],
  projects: [],
  activeProjectId: null,
  expandedProjectIds: {},
  fileTreeByProject: {},
  filesByProject: {},
  loading: false,
  error: null,

  indexingKb: false,
  lastKbIndex: null,
  kbSearching: false,
  kbSearchResults: [],
  kbCitationsCache: {},

  fetchProjectTree: async (preferredProjectId) => {
    set({ loading: true, error: null });
    try {
      const res = await getProjectTreeApi();
      const tree = res.projects;
      const currentActive = get().activeProjectId;
      let nextActive: string | null = null;
      if (preferredProjectId && tree.some((p) => p.id === preferredProjectId)) {
        nextActive = preferredProjectId;
      } else if (currentActive && tree.some((p) => p.id === currentActive)) {
        nextActive = currentActive;
      } else {
        const defaultProj = tree.find((p) => p.is_default) ?? tree[0];
        nextActive = defaultProj?.id ?? null;
      }

      set((s) => {
        const nextExpanded = { ...s.expandedProjectIds };
        // Default expand projects that have sessions or are default/active
        for (const p of tree) {
          if (nextExpanded[p.id] === undefined) {
            nextExpanded[p.id] = p.is_default || p.id === nextActive || p.sessions.length > 0;
          }
        }
        return {
          projectTree: tree,
          projects: tree,
          activeProjectId: nextActive,
          expandedProjectIds: nextExpanded,
          loading: false,
        };
      });

      if (nextActive) {
        void get().fetchFiles(nextActive);
      }
      return tree;
    } catch (err) {
      const message = err instanceof Error ? err.message : '加载项目列表失败';
      set({ loading: false, error: message });
      return [];
    }
  },

  fetchProjects: async (preferredProjectId) => {
    return get().fetchProjectTree(preferredProjectId);
  },

  selectProject: (projectId) => {
    set((s) => ({
      activeProjectId: projectId,
      expandedProjectIds: projectId
        ? { ...s.expandedProjectIds, [projectId]: true }
        : s.expandedProjectIds,
    }));
    if (projectId) {
      void get().fetchFiles(projectId);
    }
  },

  toggleProjectExpanded: (projectId) =>
    set((s) => ({
      expandedProjectIds: {
        ...s.expandedProjectIds,
        [projectId]: !s.expandedProjectIds[projectId],
      },
    })),

  expandProject: (projectId) =>
    set((s) => ({
      expandedProjectIds: { ...s.expandedProjectIds, [projectId]: true },
    })),

  createProject: async (payload) => {
    const project = await createProjectApi(payload);
    const wrapped: ProjectWithSessionsOut = { ...project, sessions: [] };
    set((s) => ({
      projectTree: [...s.projectTree, wrapped].sort((a, b) => {
        if (a.is_default !== b.is_default) return a.is_default ? -1 : 1;
        return new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime();
      }),
      projects: [project, ...s.projects],
      activeProjectId: project.id,
      expandedProjectIds: { ...s.expandedProjectIds, [project.id]: true },
    }));
    void get().fetchFiles(project.id);
    return project;
  },

  updateProject: async (projectId, payload) => {
    const updated = await updateProjectApi(projectId, payload);
    set((s) => ({
      projectTree: s.projectTree.map((p) =>
        p.id === projectId ? { ...p, ...updated } : p,
      ),
      projects: s.projects.map((p) => (p.id === projectId ? updated : p)),
    }));
    return updated;
  },

  deleteProject: async (projectId) => {
    await deleteProjectApi(projectId);
    set((s) => {
      const remaining = s.projectTree.filter((p) => p.id !== projectId);
      const nextActive =
        s.activeProjectId === projectId ? (remaining[0]?.id ?? null) : s.activeProjectId;
      return {
        projectTree: remaining,
        projects: remaining,
        activeProjectId: nextActive,
      };
    });
  },

  upsertSessionInTree: (session) =>
    set((s) => {
      const nextTree = s.projectTree.map((p) => {
        if (p.id !== session.project_id) return p;
        const exists = p.sessions.some((item) => item.id === session.id);
        const nextSessions = exists
          ? p.sessions.map((item) => (item.id === session.id ? session : item))
          : [session, ...p.sessions];
        return { ...p, sessions: sortSessionsForTree(nextSessions) };
      });
      return {
        projectTree: nextTree,
        expandedProjectIds: { ...s.expandedProjectIds, [session.project_id]: true },
      };
    }),

  removeSessionFromTree: (sessionId) =>
    set((s) => ({
      projectTree: s.projectTree.map((p) => ({
        ...p,
        sessions: p.sessions.filter((item) => item.id !== sessionId),
      })),
    })),

  fetchFiles: async (projectId) => {
    try {
      const res = await listProjectFilesApi(projectId);
      set((s) => ({
        fileTreeByProject: { ...s.fileTreeByProject, [projectId]: res.tree ?? [] },
        filesByProject: { ...s.filesByProject, [projectId]: res.entries ?? [] },
      }));
      return res.entries ?? [];
    } catch {
      return [];
    }
  },

  uploadFile: async (projectId, file, awaitParse = false, relPath) => {
    const res = await uploadProjectFileApi(projectId, file, relPath, awaitParse);
    await get().fetchFiles(projectId);
    return res;
  },

  createFileOrDir: async (projectId, path, isDir, content = '') => {
    const created = await createProjectFileOrDirApi(projectId, {
      path,
      is_dir: isDir,
      content,
    });
    await get().fetchFiles(projectId);
    return created;
  },

  renameFileOrDir: async (projectId, oldPath, newPath) => {
    const renamed = await renameProjectFileOrDirApi(projectId, {
      old_path: oldPath,
      new_path: newPath,
    });
    useUiStore.getState().renameOpenFileTab(oldPath, renamed.path);
    await get().fetchFiles(projectId);
    return renamed;
  },

  deleteFile: async (projectId, filePath) => {
    await deleteProjectFileApi(projectId, filePath);
    useUiStore.getState().closeDeletedFileTab(filePath);
    await get().fetchFiles(projectId);
  },

  indexProjectKb: async (projectId) => {
    set({ indexingKb: true });
    try {
      const res = await indexProjectKbApi(projectId);
      set({ indexingKb: false, lastKbIndex: res });
      return res;
    } catch (err) {
      set({ indexingKb: false });
      throw err;
    }
  },

  searchProjectKb: async (projectId, query, topK = 6) => {
    set({ kbSearching: true });
    try {
      const res = await searchProjectKbApi(projectId, { query, top_k: topK });
      set({ kbSearching: false, kbSearchResults: res.citations });
      return res.citations;
    } catch (err) {
      set({ kbSearching: false });
      throw err;
    }
  },

  reset: () =>
    set({
      projectTree: [],
      projects: [],
      activeProjectId: null,
      expandedProjectIds: {},
      fileTreeByProject: {},
      filesByProject: {},
      loading: false,
      error: null,
      indexingKb: false,
      lastKbIndex: null,
      kbSearching: false,
      kbSearchResults: [],
      kbCitationsCache: {},
    }),
}));
