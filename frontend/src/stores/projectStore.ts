import { create } from 'zustand';
import {
  createProjectApi,
  deleteProjectApi,
  listProjectFilesApi,
  listProjectsApi,
  uploadProjectFileApi,
} from '@/api/client';
import type { FileEntry, ProjectCreate, ProjectOut, UploadResponse } from '@/types/api';

interface ProjectState {
  projects: ProjectOut[];
  activeProjectId: string | null;
  filesByProject: Record<string, FileEntry[]>;
  loading: boolean;
  error: string | null;

  fetchProjects: (preferredProjectId?: string | null) => Promise<ProjectOut[]>;
  selectProject: (projectId: string | null) => void;
  createProject: (payload: ProjectCreate) => Promise<ProjectOut>;
  deleteProject: (projectId: string) => Promise<void>;
  fetchFiles: (projectId: string) => Promise<FileEntry[]>;
  uploadFile: (projectId: string, file: File) => Promise<UploadResponse>;
  reset: () => void;
}

export const useProjectStore = create<ProjectState>((set, get) => ({
  projects: [],
  activeProjectId: null,
  filesByProject: {},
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
    set({ activeProjectId: projectId });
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

  uploadFile: async (projectId, file) => {
    const res = await uploadProjectFileApi(projectId, file);
    await get().fetchFiles(projectId);
    return res;
  },

  reset: () =>
    set({
      projects: [],
      activeProjectId: null,
      filesByProject: {},
      loading: false,
      error: null,
    }),
}));
