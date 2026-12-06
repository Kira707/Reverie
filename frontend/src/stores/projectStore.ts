import { create } from 'zustand';
import {
  clearProjectKbApi,
  createProjectApi,
  createProjectFileOrDirApi,
  deleteProjectApi,
  deleteProjectFileApi,
  getProjectKbStatusApi,
  getProjectTreeApi,
  indexProjectKbApi,
  listProjectFilesApi,
  renameProjectFileOrDirApi,
  searchProjectKbApi,
  updateProjectApi,
  updateProjectFileApi,
  uploadProjectFileApi,
} from '@/api/client';
import type {
  ProjectFilesChangedPayload,
  SessionStatusChangedPayload,
} from '@/api/userEvents';
import type {
  CitationOut,
  FileEntry,
  FileTreeNode,
  FileUpdateResponse,
  KBIndexResponse,
  KBStatusResponse,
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
  filesRevisionByProject: Record<string, number>;
  fileRefreshNonceByProject: Record<string, number>;
  kbStatusByProject: Record<string, KBStatusResponse>;
  loading: boolean;
  error: string | null;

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
  applySessionStatusEvent: (payload: SessionStatusChangedPayload) => void;
  handleProjectFilesChanged: (payload: ProjectFilesChangedPayload) => void;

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
  updateFileContent: (
    projectId: string,
    path: string,
    content: string,
    expectedEtag?: string | null,
  ) => Promise<FileUpdateResponse>;
  renameFileOrDir: (
    projectId: string,
    oldPath: string,
    newPath: string,
  ) => Promise<FileEntry>;
  deleteFile: (projectId: string, filePath: string) => Promise<void>;

  fetchKbStatus: (projectId: string) => Promise<KBStatusResponse | null>;
  indexProjectKb: (
    projectId: string,
    mode?: 'incremental' | 'rebuild',
  ) => Promise<KBIndexResponse>;
  clearProjectKb: (projectId: string) => Promise<void>;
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
  filesRevisionByProject: {},
  fileRefreshNonceByProject: {},
  kbStatusByProject: {},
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
        const nextRevs = { ...s.filesRevisionByProject };
        for (const p of tree) {
          if (nextExpanded[p.id] === undefined) {
            nextExpanded[p.id] = p.is_default || p.id === nextActive || p.sessions.length > 0;
          }
          if (typeof p.files_revision === 'number') {
            nextRevs[p.id] = Math.max(nextRevs[p.id] ?? 0, p.files_revision);
          }
        }
        return {
          projectTree: tree,
          projects: tree,
          activeProjectId: nextActive,
          expandedProjectIds: nextExpanded,
          filesRevisionByProject: nextRevs,
          loading: false,
        };
      });

      if (nextActive) {
        useUiStore.getState().setActiveTabProject(nextActive);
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
    useUiStore.getState().setActiveTabProject(projectId);
    if (projectId && !get().filesByProject[projectId]) {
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
      filesRevisionByProject: {
        ...s.filesRevisionByProject,
        [project.id]: project.files_revision ?? 0,
      },
    }));
    useUiStore.getState().setActiveTabProject(project.id);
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
    useUiStore.getState().clearProjectTabs(projectId);
    set((s) => {
      const remaining = s.projectTree.filter((p) => p.id !== projectId);
      const nextActive =
        s.activeProjectId === projectId ? (remaining[0]?.id ?? null) : s.activeProjectId;
      useUiStore.getState().setActiveTabProject(nextActive);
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

  applySessionStatusEvent: (payload) => {
    if (payload.op === 'delete') {
      get().removeSessionFromTree(payload.session_id);
      return;
    }

    let found = false;
    set((s) => {
      const nextTree = s.projectTree.map((p) => {
        if (p.id !== payload.project_id) return p;
        const hasSession = p.sessions.some((item) => item.id === payload.session_id);
        if (!hasSession) return p;
        found = true;
        const nextSessions = p.sessions.map((item) =>
          item.id === payload.session_id
            ? {
                ...item,
                status: payload.status,
                title: payload.title ?? item.title,
                task_state: payload.task_state,
                has_unread: payload.has_unread,
                updated_at: payload.updated_at || item.updated_at,
              }
            : item,
        );
        return { ...p, sessions: sortSessionsForTree(nextSessions) };
      });
      return { projectTree: nextTree };
    });

    if (!found) {
      void get().fetchProjectTree();
    }
  },

  handleProjectFilesChanged: (payload) => {
    const prevRev = get().filesRevisionByProject[payload.project_id] ?? -1;
    if (payload.files_revision <= prevRev) return;

    set((s) => ({
      filesRevisionByProject: {
        ...s.filesRevisionByProject,
        [payload.project_id]: payload.files_revision,
      },
      fileRefreshNonceByProject: {
        ...s.fileRefreshNonceByProject,
        [payload.project_id]: (s.fileRefreshNonceByProject[payload.project_id] ?? 0) + 1,
      },
    }));

    void get().fetchFiles(payload.project_id);
  },

  fetchFiles: async (projectId) => {
    try {
      const res = await listProjectFilesApi(projectId);
      set((s) => ({
        fileTreeByProject: { ...s.fileTreeByProject, [projectId]: res.tree ?? [] },
        filesByProject: { ...s.filesByProject, [projectId]: res.entries ?? [] },
        filesRevisionByProject:
          typeof res.files_revision === 'number'
            ? {
                ...s.filesRevisionByProject,
                [projectId]: Math.max(s.filesRevisionByProject[projectId] ?? 0, res.files_revision),
              }
            : s.filesRevisionByProject,
      }));
      return res.entries ?? [];
    } catch {
      return [];
    }
  },

  uploadFile: async (projectId, file, awaitParse = false, relPath) => {
    const res = await uploadProjectFileApi(projectId, file, relPath, awaitParse);
    await get().fetchFiles(projectId);
    set((s) => ({
      fileRefreshNonceByProject: {
        ...s.fileRefreshNonceByProject,
        [projectId]: (s.fileRefreshNonceByProject[projectId] ?? 0) + 1,
      },
    }));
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

  updateFileContent: async (projectId, path, content, expectedEtag) => {
    const updated = await updateProjectFileApi(projectId, {
      path,
      content,
      expected_etag: expectedEtag ?? undefined,
    });
    set((s) => ({
      filesRevisionByProject: {
        ...s.filesRevisionByProject,
        [projectId]: Math.max(s.filesRevisionByProject[projectId] ?? 0, updated.files_revision),
      },
    }));
    void get().fetchFiles(projectId);
    return updated;
  },

  renameFileOrDir: async (projectId, oldPath, newPath) => {
    const renamed = await renameProjectFileOrDirApi(projectId, {
      old_path: oldPath,
      new_path: newPath,
    });
    useUiStore.getState().renameOpenFileTab(oldPath, renamed.path, projectId);
    await get().fetchFiles(projectId);
    return renamed;
  },

  deleteFile: async (projectId, filePath) => {
    await deleteProjectFileApi(projectId, filePath);
    useUiStore.getState().closeDeletedFileTab(filePath, projectId);
    await get().fetchFiles(projectId);
  },

  fetchKbStatus: async (projectId) => {
    try {
      const status = await getProjectKbStatusApi(projectId);
      set((s) => ({
        kbStatusByProject: { ...s.kbStatusByProject, [projectId]: status },
      }));
      return status;
    } catch {
      return null;
    }
  },

  indexProjectKb: async (projectId, mode = 'incremental') => {
    set({ indexingKb: true });
    try {
      const res = await indexProjectKbApi(projectId, mode);
      set({ indexingKb: false, lastKbIndex: res });
      void get().fetchKbStatus(projectId);
      return res;
    } catch (err) {
      set({ indexingKb: false });
      throw err;
    }
  },

  clearProjectKb: async (projectId) => {
    set({ indexingKb: true });
    try {
      await clearProjectKbApi(projectId);
      set({ indexingKb: false, kbSearchResults: [] });
      void get().fetchKbStatus(projectId);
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
      filesRevisionByProject: {},
      fileRefreshNonceByProject: {},
      kbStatusByProject: {},
      loading: false,
      error: null,
      indexingKb: false,
      lastKbIndex: null,
      kbSearching: false,
      kbSearchResults: [],
      kbCitationsCache: {},
    }),
}));
