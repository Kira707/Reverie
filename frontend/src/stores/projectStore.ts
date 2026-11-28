import { create } from 'zustand';
import {
  createProjectApi,
  deleteProjectApi,
  deleteProjectFileApi,
  indexProjectKbApi,
  listProjectFilesApi,
  listProjectsApi,
  searchProjectKbApi,
  updateProjectApi,
  uploadProjectFileApi,
} from '@/api/client';
import type {
  CitationOut,
  FileEntry,
  KBIndexResponse,
  ProjectCreate,
  ProjectOut,
  ProjectUpdate,
  UploadResponse,
} from '@/types/api';

interface ProjectState {
  projects: ProjectOut[];
  activeProjectId: string | null;
  filesByProject: Record<string, FileEntry[]>;
  indexingKb: boolean;
  lastKbIndex: KBIndexResponse | null;
  kbSearching: boolean;
  kbSearchResults: CitationOut[];
  kbCitationsCache: Record<string, CitationOut>;
  loading: boolean;
  error: string | null;

  fetchProjects: (preferredProjectId?: string | null) => Promise<ProjectOut[]>;
  selectProject: (projectId: string | null) => void;
  createProject: (payload: ProjectCreate) => Promise<ProjectOut>;
  updateProject: (projectId: string, payload: ProjectUpdate) => Promise<ProjectOut>;
  deleteProject: (projectId: string) => Promise<void>;
  fetchFiles: (projectId: string) => Promise<FileEntry[]>;
  uploadFile: (projectId: string, file: File, awaitParse?: boolean) => Promise<UploadResponse>;
  deleteFile: (projectId: string, filePath: string) => Promise<void>;
  indexProjectKb: (projectId: string) => Promise<KBIndexResponse>;
  searchProjectKb: (projectId: string, query: string, topK?: number) => Promise<CitationOut[]>;
  reset: () => void;
}

export const useProjectStore = create<ProjectState>((set, get) => ({
  projects: [],
  activeProjectId: null,
  filesByProject: {},
  indexingKb: false,
  lastKbIndex: null,
  kbSearching: false,
  kbSearchResults: [],
  kbCitationsCache: {},
  loading: false,
  error: null,

  fetchProjects: async (preferredProjectId) => {
    set({ loading: true, error: null });
    try {
      const projects = await listProjectsApi();
      const currentActive = get().activeProjectId;
      let nextActive: string | null = null;
      if (preferredProjectId && projects.some((p) => p.id === preferredProjectId)) {
        nextActive = preferredProjectId;
      } else if (currentActive && projects.some((p) => p.id === currentActive)) {
        nextActive = currentActive;
      } else {
        nextActive = projects[0]?.id ?? null;
      }
      set({ projects, activeProjectId: nextActive, loading: false });
      if (nextActive) {
        void get().fetchFiles(nextActive);
      }
      return projects;
    } catch (err) {
      const message = err instanceof Error ? err.message : '加载项目失败';
      set({ loading: false, error: message });
      return [];
    }
  },

  selectProject: (projectId) => {
    set({ activeProjectId: projectId, kbSearchResults: [], lastKbIndex: null });
    if (projectId) {
      void get().fetchFiles(projectId);
    }
  },

  createProject: async (payload) => {
    const project = await createProjectApi(payload);
    set((s) => ({
      projects: [project, ...s.projects],
      activeProjectId: project.id,
    }));
    void get().fetchFiles(project.id);
    return project;
  },

  updateProject: async (projectId, payload) => {
    const updated = await updateProjectApi(projectId, payload);
    set((s) => ({
      projects: s.projects.map((p) => (p.id === projectId ? updated : p)),
    }));
    return updated;
  },

  deleteProject: async (projectId) => {
    await deleteProjectApi(projectId);
    set((s) => {
      const remaining = s.projects.filter((p) => p.id !== projectId);
      const nextActive =
        s.activeProjectId === projectId ? (remaining[0]?.id ?? null) : s.activeProjectId;
      return { projects: remaining, activeProjectId: nextActive };
    });
  },

  fetchFiles: async (projectId) => {
    try {
      const res = await listProjectFilesApi(projectId);
      set((s) => ({
        filesByProject: { ...s.filesByProject, [projectId]: res.entries },
      }));
      return res.entries;
    } catch {
      return [];
    }
  },

  uploadFile: async (projectId, file, awaitParse = false) => {
    const res = await uploadProjectFileApi(projectId, file, undefined, awaitParse);
    await get().fetchFiles(projectId);
    return res;
  },

  deleteFile: async (projectId, filePath) => {
    await deleteProjectFileApi(projectId, filePath);
    await get().fetchFiles(projectId);
  },

  indexProjectKb: async (projectId) => {
    set({ indexingKb: true });
    try {
      const res = await indexProjectKbApi(projectId);
      set((s) => ({
        indexingKb: false,
        lastKbIndex: res,
        projects: s.projects.map((p) =>
          p.id === projectId ? { ...p, rag_enabled: res.rag_enabled } : p,
        ),
      }));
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
      set((s) => {
        const nextCache = { ...s.kbCitationsCache };
        for (const c of res.citations) {
          nextCache[c.chunk_id] = c;
        }
        return {
          kbSearching: false,
          kbSearchResults: res.citations,
          kbCitationsCache: nextCache,
        };
      });
      return res.citations;
    } catch (err) {
      set({ kbSearching: false });
      throw err;
    }
  },

  reset: () =>
    set({
      projects: [],
      activeProjectId: null,
      filesByProject: {},
      indexingKb: false,
      lastKbIndex: null,
      kbSearching: false,
      kbSearchResults: [],
      kbCitationsCache: {},
      loading: false,
      error: null,
    }),
}));
