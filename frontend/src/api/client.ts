/**
 * Typed REST API client with Cookie auth + Double-Submit CSRF header injection.
 * Strictly aligned with frozen backend `main@afeea86`.
 */

import type {
  ApiErrorEnvelope,
  ApiKeyCreate,
  ApiKeyOut,
  ApiKeyUpdate,
  AuthResponse,
  CompactRequest,
  CompactResponse,
  DiscoverModelsRequest,
  DiscoverModelsResponse,
  DuplicateSessionRequest,
  EventPageResponse,
  ExtensionsOverviewOut,
  ExtensionTokenEstimateOut,
  FileCreateRequest,
  FileEntry,
  FilePreviewResponse,
  FileRenameRequest,
  FileTreeResponse,
  FileUpdateRequest,
  FileUpdateResponse,
  InterruptResponse,
  KBIndexRequest,
  KBIndexResponse,
  KBSearchRequest,
  KBSearchResponse,
  KBStatusResponse,
  LoginRequest,
  LorebookExtensionCreate,
  LorebookExtensionOut,
  LorebookExtensionUpdate,
  McpConnectionTestOut,
  McpExtensionCreate,
  McpExtensionOut,
  McpExtensionUpdate,
  MemoryOut,
  MemoryReviewAction,
  MemoryUpdate,
  MessageFeedbackCreate,
  MessageFeedbackReceipt,
  PresetExtensionCreate,
  PresetExtensionOut,
  PresetExtensionUpdate,
  ProfileUpdate,
  ProjectCreate,
  ProjectOut,
  ProjectSkillOut,
  ProjectSkillsOut,
  ProjectSkillStatus,
  ProjectTreeResponse,
  ProjectUpdate,
  ProviderCreate,
  ProviderOut,
  ProvidersListResponse,
  ProviderUpdate,
  QuotaOut,
  RegisterRequest,
  RollbackResponse,
  SessionCreate,
  SessionDetailOut,
  SessionOut,
  SessionSearchHit,
  SessionStatusOut,
  SessionUpdate,
  SkillExtensionCreate,
  SkillExtensionOut,
  SkillExtensionUpdate,
  StructuredPromptViewOut,
  TurnSummaryOut,
  TurnTraceOut,
  UploadResponse,
  UserOut,
  UserPreferencesOut,
  UserSettingsUpdate,
  WebSearchProbeOut,
  WebSearchProbeRequest,
  WorkspaceInstructionOut,
  WorkspaceInstructionUpdate,
} from '@/types/api';

export function getMemoryApi(projectId: string | null): Promise<MemoryOut> {
  return apiFetch(`/api/memory${projectId ? `?project_id=${projectId}` : ''}`);
}

export function reviewMemoryApi(id: string, action: MemoryReviewAction): Promise<void> {
  return apiFetch(`/api/memory/proposals/${id}/review`, { method: 'POST', body: JSON.stringify({ action }) });
}

export function updateMemoryApi(id: string, data: MemoryUpdate): Promise<void> {
  return apiFetch(`/api/memory/entries/${id}`, { method: 'PATCH', body: JSON.stringify(data) });
}

export function getWorkspaceInstructionApi(project: string): Promise<WorkspaceInstructionOut> {
  return apiFetch(`/api/projects/${project}/workspace-instruction`);
}

export function updateWorkspaceInstructionApi(project: string, data: WorkspaceInstructionUpdate): Promise<WorkspaceInstructionOut> {
  return apiFetch(`/api/projects/${project}/workspace-instruction`, { method: 'PATCH', body: JSON.stringify(data) });
}

const CSRF_COOKIE_NAME = 'reverie_csrf';
const CSRF_HEADER_NAME = 'X-CSRF-Token';
const CSRF_EXEMPT_PATHS = new Set(['/api/auth/login', '/api/auth/register']);
const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export class ReverieApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = 'ReverieApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

let memoryCsrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null): void {
  memoryCsrfToken = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function readCookie(name: string): string | null {
  if (typeof document === 'undefined' || !document.cookie) return null;
  const parts = document.cookie.split(';');
  const prefix = `${name}=`;
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

export function getActiveCsrfToken(): string | null {
  return readCookie(CSRF_COOKIE_NAME) ?? memoryCsrfToken;
}

export async function parseErrorResponse(res: Response): Promise<ReverieApiError> {
  let code = `http_${res.status}`;
  let message = res.statusText || `Request failed (${res.status})`;
  let details: Record<string, unknown> = {};

  try {
    const body = (await res.json()) as ApiErrorEnvelope;
    if (body?.error) {
      if (body.error.code) code = body.error.code;
      if (body.error.message) message = body.error.message;
      if (body.error.details) details = body.error.details;
    } else if (typeof body?.detail === 'string') {
      message = body.detail;
    } else if (Array.isArray(body?.detail) && body.detail.length > 0) {
      const first = body.detail[0] as { msg?: string; loc?: unknown[] };
      const loc = Array.isArray(first.loc) ? first.loc.join('.') : '';
      message = first.msg ? (loc ? `${loc}: ${first.msg}` : first.msg) : message;
      code = 'validation_error';
    }
  } catch {
    // Non-JSON error body; keep HTTP status fallback.
  }

  return new ReverieApiError(res.status, code, message, details);
}

interface ApiFetchOptions extends RequestInit {
  skipUnauthorizedRedirect?: boolean;
}

export function isAbortError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && 'name' in error && error.name === 'AbortError';
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { skipUnauthorizedRedirect = false, headers: rawHeaders, ...rest } = options;
  const method = (rest.method ?? 'GET').toUpperCase();
  const headers = new Headers(rawHeaders);

  if (rest.body !== undefined && !(rest.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  if (MUTATING_METHODS.has(method) && !CSRF_EXEMPT_PATHS.has(path)) {
    const csrf = getActiveCsrfToken();
    if (csrf && !headers.has(CSRF_HEADER_NAME)) {
      headers.set(CSRF_HEADER_NAME, csrf);
    }
  }

  const res = await fetch(path, {
    ...rest,
    method,
    headers,
    credentials: 'include',
  });

  if (!res.ok) {
    const err = await parseErrorResponse(res);
    if (res.status === 401 && !skipUnauthorizedRedirect && unauthorizedHandler) {
      unauthorizedHandler();
    }
    throw err;
  }

  if (res.status === 204) {
    return undefined as T;
  }

  return (await res.json()) as T;
}

export function waitForRequest<T>(request: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const cancel = () => reject(signal.reason);
    if (signal.aborted) cancel();
    else signal.addEventListener('abort', cancel, { once: true });
    void request.then(
      (value) => {
        signal.removeEventListener('abort', cancel);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener('abort', cancel);
        reject(error);
      },
    );
  });
}

function readSnapshot<T>(path: string, signal?: AbortSignal): Promise<T> {
  if (!signal) return apiFetch<T>(path);
  if (signal.aborted) return Promise.reject(signal.reason);
  // A superseded view stops waiting while the issued read finishes.
  return waitForRequest(apiFetch<T>(path), signal);
}

/* --- Auth API --- */

export async function loginApi(payload: LoginRequest): Promise<AuthResponse> {
  const res = await apiFetch<AuthResponse>('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify(payload),
    skipUnauthorizedRedirect: true,
  });
  setCsrfToken(res.csrf_token);
  return res;
}

export async function registerApi(payload: RegisterRequest): Promise<AuthResponse> {
  const res = await apiFetch<AuthResponse>('/api/auth/register', {
    method: 'POST',
    body: JSON.stringify(payload),
    skipUnauthorizedRedirect: true,
  });
  setCsrfToken(res.csrf_token);
  return res;
}

export async function logoutApi(): Promise<void> {
  try {
    await apiFetch<void>('/api/auth/logout', {
      method: 'POST',
      skipUnauthorizedRedirect: true,
    });
  } finally {
    setCsrfToken(null);
  }
}

export function getMeApi(): Promise<UserOut | null> {
  return apiFetch<UserOut | null>('/api/auth/session', { skipUnauthorizedRedirect: true });
}

export function recordMessageFeedbackApi(sessionId: string, payload: MessageFeedbackCreate): Promise<MessageFeedbackReceipt> {
  return apiFetch(`/api/sessions/${sessionId}/feedback`, { method: 'POST', body: JSON.stringify(payload) });
}

/* --- Account Profile, Settings, Web Search Probe & Quota API --- */

export function updateProfileApi(payload: ProfileUpdate): Promise<UserOut> {
  return apiFetch<UserOut>('/api/account/profile', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function getUserSettingsApi(): Promise<UserPreferencesOut> {
  return apiFetch<UserPreferencesOut>('/api/account/settings');
}

export function updateUserSettingsApi(payload: UserSettingsUpdate): Promise<UserPreferencesOut> {
  return apiFetch<UserPreferencesOut>('/api/account/settings', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function testWebSearchProviderApi(
  payload: WebSearchProbeRequest,
): Promise<WebSearchProbeOut> {
  return apiFetch<WebSearchProbeOut>('/api/account/settings/web-search/test', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getQuotaApi(): Promise<QuotaOut> {
  return apiFetch<QuotaOut>('/api/account/quota');
}

/* --- Two-Level Model Providers API (/api/providers) --- */

export function listProvidersApi(): Promise<ProvidersListResponse> {
  return apiFetch<ProvidersListResponse>('/api/providers');
}

export function createProviderApi(payload: ProviderCreate): Promise<ProviderOut> {
  return apiFetch<ProviderOut>('/api/providers', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateProviderApi(
  providerId: string,
  payload: ProviderUpdate,
): Promise<ProviderOut> {
  return apiFetch<ProviderOut>(`/api/providers/${encodeURIComponent(providerId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deleteProviderApi(providerId: string): Promise<void> {
  return apiFetch<void>(`/api/providers/${encodeURIComponent(providerId)}`, {
    method: 'DELETE',
  });
}

export function discoverProviderModelsApi(
  payload: DiscoverModelsRequest,
): Promise<DiscoverModelsResponse> {
  return apiFetch<DiscoverModelsResponse>('/api/providers/discover-models', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/* Legacy API key endpoints kept for compatibility */
export function listApiKeysApi(): Promise<ApiKeyOut[]> {
  return apiFetch<ApiKeyOut[]>('/api/account/api-keys');
}
export function createApiKeyApi(payload: ApiKeyCreate): Promise<ApiKeyOut> {
  return apiFetch<ApiKeyOut>('/api/account/api-keys', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}
export function updateApiKeyApi(keyId: string, payload: ApiKeyUpdate): Promise<ApiKeyOut> {
  return apiFetch<ApiKeyOut>(`/api/account/api-keys/${encodeURIComponent(keyId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}
export function deleteApiKeyApi(keyId: string): Promise<void> {
  return apiFetch<void>(`/api/account/api-keys/${encodeURIComponent(keyId)}`, {
    method: 'DELETE',
  });
}

/* --- Projects, Project Tree, Workspace Files & Inline Edit API --- */

export function listProjectsApi(): Promise<ProjectOut[]> {
  return apiFetch<ProjectOut[]>('/api/projects');
}

export function listProjectSkillsApi(projectId: string): Promise<ProjectSkillsOut> {
  return apiFetch<ProjectSkillsOut>(`/api/projects/${encodeURIComponent(projectId)}/skills`);
}

export function updateProjectSkillApi(
  projectId: string, skill: ProjectSkillOut, status: ProjectSkillStatus,
): Promise<ProjectSkillOut> {
  return apiFetch<ProjectSkillOut>(
    `/api/projects/${encodeURIComponent(projectId)}/skills/${encodeURIComponent(skill.name)}`,
    { method: 'PATCH', body: JSON.stringify({ status, expected_revision: skill.revision }) },
  );
}

export function getProjectTreeApi(): Promise<ProjectTreeResponse> {
  return apiFetch<ProjectTreeResponse>('/api/projects/tree');
}

export function createProjectApi(payload: ProjectCreate): Promise<ProjectOut> {
  return apiFetch<ProjectOut>('/api/projects', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateProjectApi(projectId: string, payload: ProjectUpdate): Promise<ProjectOut> {
  return apiFetch<ProjectOut>(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deleteProjectApi(projectId: string): Promise<void> {
  return apiFetch<void>(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: 'DELETE',
  });
}

export function listProjectFilesApi(projectId: string): Promise<FileTreeResponse> {
  return apiFetch<FileTreeResponse>(`/api/projects/${encodeURIComponent(projectId)}/files`);
}

export function previewProjectFileApi(
  projectId: string,
  filePath: string,
  full = false,
  lines?: { start: number; end: number },
  signal?: AbortSignal,
): Promise<FilePreviewResponse> {
  const qs = new URLSearchParams({ path: filePath });
  if (full) qs.set('full', 'true');
  if (lines) {
    qs.set('start_line', String(lines.start));
    qs.set('end_line', String(lines.end));
  }
  return apiFetch<FilePreviewResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/files/preview?${qs.toString()}`,
    { signal },
  );
}

export function updateProjectFileApi(
  projectId: string,
  payload: FileUpdateRequest,
): Promise<FileUpdateResponse> {
  return apiFetch<FileUpdateResponse>(`/api/projects/${encodeURIComponent(projectId)}/files`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function getProjectFileRawUrl(projectId: string, filePath: string): string {
  const qs = new URLSearchParams({ path: filePath });
  return `/api/projects/${encodeURIComponent(projectId)}/files/raw?${qs.toString()}`;
}

export async function fetchProjectPdfBlob(url: string, signal: AbortSignal): Promise<Blob> {
  const response = await fetch(url, { credentials: 'same-origin', signal });
  if (!response.ok) throw await parseErrorResponse(response);
  if (!/^application\/pdf\b/i.test(response.headers.get('Content-Type') ?? '')) {
    throw new Error('Expected a PDF response');
  }
  return response.blob();
}

export function getProjectFileDownloadUrl(projectId: string, filePath: string): string {
  const qs = new URLSearchParams({ path: filePath });
  return `/api/projects/${encodeURIComponent(projectId)}/files/download?${qs.toString()}`;
}

export function createProjectFileOrDirApi(
  projectId: string,
  payload: FileCreateRequest,
): Promise<FileEntry> {
  return apiFetch<FileEntry>(`/api/projects/${encodeURIComponent(projectId)}/files/create`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function renameProjectFileOrDirApi(
  projectId: string,
  payload: FileRenameRequest,
): Promise<FileEntry> {
  return apiFetch<FileEntry>(`/api/projects/${encodeURIComponent(projectId)}/files/rename`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function uploadProjectFileApi(
  projectId: string,
  file: File,
  relPath?: string,
  awaitParse = false,
): Promise<UploadResponse> {
  const form = new FormData();
  form.append('file', file);
  if (relPath) form.append('path', relPath);
  const qs = new URLSearchParams({ await_parse: String(awaitParse) });
  return apiFetch<UploadResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/files?${qs.toString()}`,
    {
      method: 'POST',
      body: form,
    },
  );
}

export function deleteProjectFileApi(projectId: string, filePath: string): Promise<void> {
  const qs = new URLSearchParams({ path: filePath });
  return apiFetch<void>(
    `/api/projects/${encodeURIComponent(projectId)}/files?${qs.toString()}`,
    { method: 'DELETE' },
  );
}

/* --- Project Hybrid RAG Knowledge Base API (/api/projects/{pid}/kb/*) --- */

export function getProjectKbStatusApi(projectId: string): Promise<KBStatusResponse> {
  return apiFetch<KBStatusResponse>(`/api/projects/${encodeURIComponent(projectId)}/kb`);
}

export function indexProjectKbApi(
  projectId: string,
  mode: KBIndexRequest['mode'] = 'incremental',
): Promise<KBIndexResponse> {
  return apiFetch<KBIndexResponse>(`/api/projects/${encodeURIComponent(projectId)}/kb/index`, {
    method: 'POST',
    body: JSON.stringify({ mode }),
  });
}

export function searchProjectKbApi(
  projectId: string,
  payload: KBSearchRequest,
): Promise<KBSearchResponse> {
  return apiFetch<KBSearchResponse>(`/api/projects/${encodeURIComponent(projectId)}/kb/search`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function clearProjectKbApi(projectId: string): Promise<void> {
  return apiFetch<void>(`/api/projects/${encodeURIComponent(projectId)}/kb`, {
    method: 'DELETE',
  });
}

/* --- Unified Extensions API (/api/extensions/*) --- */

export function getExtensionsOverviewApi(): Promise<ExtensionsOverviewOut> {
  return apiFetch<ExtensionsOverviewOut>('/api/extensions');
}

export function getExtensionTokenEstimateApi(): Promise<ExtensionTokenEstimateOut> {
  return apiFetch<ExtensionTokenEstimateOut>('/api/extensions/token-estimate');
}

export function createSkillExtensionApi(payload: SkillExtensionCreate): Promise<SkillExtensionOut> {
  return apiFetch<SkillExtensionOut>('/api/extensions/skills', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateSkillExtensionApi(
  skillId: string,
  payload: SkillExtensionUpdate,
): Promise<SkillExtensionOut> {
  return apiFetch<SkillExtensionOut>(`/api/extensions/skills/${encodeURIComponent(skillId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deleteSkillExtensionApi(skillId: string): Promise<void> {
  return apiFetch<void>(`/api/extensions/skills/${encodeURIComponent(skillId)}`, {
    method: 'DELETE',
  });
}

export function createMcpExtensionApi(payload: McpExtensionCreate): Promise<McpExtensionOut> {
  return apiFetch<McpExtensionOut>('/api/extensions/mcps', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateMcpExtensionApi(
  mcpId: string,
  payload: McpExtensionUpdate,
): Promise<McpExtensionOut> {
  return apiFetch<McpExtensionOut>(`/api/extensions/mcps/${encodeURIComponent(mcpId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deleteMcpExtensionApi(mcpId: string): Promise<void> {
  return apiFetch<void>(`/api/extensions/mcps/${encodeURIComponent(mcpId)}`, {
    method: 'DELETE',
  });
}

export function testMcpExtensionApi(mcpId: string): Promise<McpConnectionTestOut> {
  return apiFetch<McpConnectionTestOut>(
    `/api/extensions/mcps/${encodeURIComponent(mcpId)}/test`,
    { method: 'POST' },
  );
}

export function createPresetExtensionApi(
  payload: PresetExtensionCreate,
): Promise<PresetExtensionOut> {
  return apiFetch<PresetExtensionOut>('/api/extensions/presets', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updatePresetExtensionApi(
  presetId: string,
  payload: PresetExtensionUpdate,
): Promise<PresetExtensionOut> {
  return apiFetch<PresetExtensionOut>(`/api/extensions/presets/${encodeURIComponent(presetId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deletePresetExtensionApi(presetId: string): Promise<void> {
  return apiFetch<void>(`/api/extensions/presets/${encodeURIComponent(presetId)}`, {
    method: 'DELETE',
  });
}

export function createLorebookExtensionApi(
  payload: LorebookExtensionCreate,
): Promise<LorebookExtensionOut> {
  return apiFetch<LorebookExtensionOut>('/api/extensions/lorebooks', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateLorebookExtensionApi(
  lorebookId: string,
  payload: LorebookExtensionUpdate,
): Promise<LorebookExtensionOut> {
  return apiFetch<LorebookExtensionOut>(
    `/api/extensions/lorebooks/${encodeURIComponent(lorebookId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
}

export function deleteLorebookExtensionApi(lorebookId: string): Promise<void> {
  return apiFetch<void>(`/api/extensions/lorebooks/${encodeURIComponent(lorebookId)}`, {
    method: 'DELETE',
  });
}

/* --- Sessions, Telemetry Status, Interactions, Rollback & Turn Trace API --- */

export function listSessionsApi(params?: {
  project_id?: string;
  q?: string;
}): Promise<SessionOut[]> {
  const qs = new URLSearchParams();
  if (params?.project_id) qs.set('project_id', params.project_id);
  if (params?.q) qs.set('q', params.q);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiFetch<SessionOut[]>(`/api/sessions${suffix}`);
}

export function searchSessionsApi(q: string, signal?: AbortSignal): Promise<SessionSearchHit[]> {
  const params = new URLSearchParams({ q });
  return apiFetch<SessionSearchHit[]>(`/api/sessions/search?${params}`, { signal });
}

export function createSessionApi(payload: SessionCreate): Promise<SessionOut> {
  return apiFetch<SessionOut>('/api/sessions', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getSessionDetailApi(sessionId: string, signal?: AbortSignal): Promise<SessionDetailOut> {
  return readSnapshot<SessionDetailOut>(`/api/sessions/${encodeURIComponent(sessionId)}`, signal);
}

export function updateSessionApi(
  sessionId: string,
  payload: SessionUpdate,
): Promise<SessionOut> {
  return apiFetch<SessionOut>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function markSessionReadApi(sessionId: string): Promise<SessionOut> {
  return apiFetch<SessionOut>(`/api/sessions/${encodeURIComponent(sessionId)}/read`, {
    method: 'POST',
  });
}

export function duplicateSessionApi(
  sessionId: string,
  payload: DuplicateSessionRequest = {},
): Promise<SessionOut> {
  return apiFetch<SessionOut>(`/api/sessions/${encodeURIComponent(sessionId)}/duplicate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function deleteSessionApi(sessionId: string): Promise<void> {
  return apiFetch<void>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}

export function interruptSessionApi(sessionId: string): Promise<InterruptResponse> {
  return apiFetch<InterruptResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/interrupt`,
    { method: 'POST' },
  );
}

export function forkSessionApi(sessionId: string, atSeq: number): Promise<SessionOut> {
  const qs = new URLSearchParams({ seq: String(atSeq) });
  return apiFetch<SessionOut>(
    `/api/sessions/${encodeURIComponent(sessionId)}/fork?${qs.toString()}`,
    { method: 'POST' },
  );
}

export function rollbackSessionApi(sessionId: string): Promise<RollbackResponse> {
  return apiFetch<RollbackResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/rollback`, {
    method: 'POST',
  });
}

export function compactSessionApi(
  sessionId: string,
  payload: CompactRequest = {},
): Promise<CompactResponse> {
  return apiFetch<CompactResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/compact`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getSessionMessagesApi(
  sessionId: string,
  params?: {
    before?: number;
    after?: number;
    limit?: number;
  },
): Promise<EventPageResponse> {
  const qs = new URLSearchParams();
  if (params?.before !== undefined) qs.set('before', String(params.before));
  if (params?.after !== undefined) qs.set('after', String(params.after));
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiFetch<EventPageResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages${suffix}`,
  );
}

export function getSessionStatusApi(sessionId: string, signal?: AbortSignal): Promise<SessionStatusOut> {
  return readSnapshot<SessionStatusOut>(`/api/sessions/${encodeURIComponent(sessionId)}/status`, signal);
}

export function listSessionTurnsApi(sessionId: string, signal?: AbortSignal): Promise<TurnSummaryOut[]> {
  return readSnapshot<TurnSummaryOut[]>(`/api/sessions/${encodeURIComponent(sessionId)}/turns`, signal);
}

export function getTurnTraceApi(sessionId: string, turnIndex: number): Promise<TurnTraceOut> {
  return apiFetch<TurnTraceOut>(
    `/api/sessions/${encodeURIComponent(sessionId)}/turns/${turnIndex}/trace`,
  );
}

export function getEventsPageApi(
  sessionId: string,
  params?: {
    before?: number;
    after?: number;
    limit?: number;
    conversation_only?: boolean;
  },
  signal?: AbortSignal,
): Promise<EventPageResponse> {
  const qs = new URLSearchParams();
  if (params?.before !== undefined) qs.set('before', String(params.before));
  if (params?.after !== undefined) qs.set('after', String(params.after));
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  if (params?.conversation_only !== undefined) {
    qs.set('conversation_only', String(params.conversation_only));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return readSnapshot<EventPageResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/events/page${suffix}`,
    signal,
  );
}

export function getPromptViewApi(sessionId: string): Promise<StructuredPromptViewOut> {
  return apiFetch<StructuredPromptViewOut>(
    `/api/sessions/${encodeURIComponent(sessionId)}/prompt-view`,
  );
}
