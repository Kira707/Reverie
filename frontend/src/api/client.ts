/**
 * Typed REST API client with Cookie auth + Double-Submit CSRF header injection.
 * Aligned with backend V2 routers: auth, configs (profile/settings/providers/extensions),
 * projects (tree + file CRUD), sessions (quick-start/update/read/duplicate/status/turns/trace).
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
  EvalRunDetailOut,
  EvalRunListItemOut,
  EvalTaskTrajectoryOut,
  EventPageResponse,
  ExtensionsOverviewOut,
  ExtensionTokenEstimateOut,
  FileCreateRequest,
  FileEntry,
  FilePreviewResponse,
  FileRenameRequest,
  FileTreeResponse,
  KBIndexResponse,
  KBSearchRequest,
  KBSearchResponse,
  LoginRequest,
  LorebookExtensionCreate,
  LorebookExtensionOut,
  LorebookExtensionUpdate,
  McpExtensionCreate,
  McpExtensionOut,
  McpExtensionUpdate,
  PresetExtensionCreate,
  PresetExtensionOut,
  PresetExtensionUpdate,
  ProfileUpdate,
  ProjectCreate,
  ProjectOut,
  ProjectTreeResponse,
  ProjectUpdate,
  ProviderCreate,
  ProviderOut,
  ProvidersListResponse,
  ProviderUpdate,
  QuotaOut,
  RegisterRequest,
  RollbackResponse,
  RuntimeConfigCreate,
  RuntimeConfigKind,
  RuntimeConfigOut,
  RuntimeConfigUpdate,
  SessionCreate,
  SessionDetailOut,
  SessionOut,
  SessionStatusOut,
  SessionUpdate,
  SkillExtensionCreate,
  SkillExtensionOut,
  SkillExtensionUpdate,
  SkillsScanResponse,
  StructuredPromptViewOut,
  TurnSummaryOut,
  TurnTraceOut,
  UploadResponse,
  UserOut,
  UserPreferencesOut,
  UserSettingsUpdate,
  InterruptResponse,
} from '@/types/api';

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

export function getMeApi(): Promise<UserOut> {
  return apiFetch<UserOut>('/api/auth/me', { skipUnauthorizedRedirect: true });
}

/* --- Account Profile, Settings & Quota API --- */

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

/* Legacy API key endpoints kept temporarily */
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

/* --- Projects, Project Tree & Workspace File CRUD API --- */

export function listProjectsApi(): Promise<ProjectOut[]> {
  return apiFetch<ProjectOut[]>('/api/projects');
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
): Promise<FilePreviewResponse> {
  const qs = new URLSearchParams({ path: filePath });
  return apiFetch<FilePreviewResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/files/preview?${qs.toString()}`,
  );
}

export function getProjectFileDownloadUrl(projectId: string, filePath: string): string {
  const qs = new URLSearchParams({ path: filePath });
  return `/api/projects/${encodeURIComponent(projectId)}/files/download?${qs.toString()}`;
}

export function createProjectFileOrDirApi(
  projectId: string,
  payload: FileCreateRequest,
): Promise<FileEntry> {
  return apiFetch<FileEntry>(
    `/api/projects/${encodeURIComponent(projectId)}/files/create`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

export function renameProjectFileOrDirApi(
  projectId: string,
  payload: FileRenameRequest,
): Promise<FileEntry> {
  return apiFetch<FileEntry>(
    `/api/projects/${encodeURIComponent(projectId)}/files/rename`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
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
  return apiFetch<SkillExtensionOut>(
    `/api/extensions/skills/${encodeURIComponent(skillId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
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
  return apiFetch<PresetExtensionOut>(
    `/api/extensions/presets/${encodeURIComponent(presetId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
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

/* --- Sessions, Telemetry Status & Turn Trace API --- */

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

export function createSessionApi(payload: SessionCreate): Promise<SessionOut> {
  return apiFetch<SessionOut>('/api/sessions', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getSessionDetailApi(sessionId: string): Promise<SessionDetailOut> {
  return apiFetch<SessionDetailOut>(`/api/sessions/${encodeURIComponent(sessionId)}`);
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

export function compactSessionApi(
  sessionId: string,
  payload: CompactRequest = {},
): Promise<CompactResponse> {
  return apiFetch<CompactResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/compact`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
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

export function getSessionStatusApi(sessionId: string): Promise<SessionStatusOut> {
  return apiFetch<SessionStatusOut>(`/api/sessions/${encodeURIComponent(sessionId)}/status`);
}

export function listSessionTurnsApi(sessionId: string): Promise<TurnSummaryOut[]> {
  return apiFetch<TurnSummaryOut[]>(`/api/sessions/${encodeURIComponent(sessionId)}/turns`);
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
): Promise<EventPageResponse> {
  const qs = new URLSearchParams();
  if (params?.before !== undefined) qs.set('before', String(params.before));
  if (params?.after !== undefined) qs.set('after', String(params.after));
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  if (params?.conversation_only !== undefined) {
    qs.set('conversation_only', String(params.conversation_only));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiFetch<EventPageResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/events/page${suffix}`,
  );
}

export function getPromptViewApi(sessionId: string): Promise<StructuredPromptViewOut> {
  return apiFetch<StructuredPromptViewOut>(
    `/api/sessions/${encodeURIComponent(sessionId)}/prompt-view`,
  );
}

/* Legacy stubs retained until Step 4 cleanup */
export function getProjectArchiveUrl(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/files`;
}
export function getProjectArchiveDownloadUrl(projectId: string): string {
  return getProjectArchiveUrl(projectId);
}
export function indexProjectKbApi(projectId: string): Promise<KBIndexResponse> {
  return apiFetch<KBIndexResponse>(`/api/projects/${encodeURIComponent(projectId)}/kb/index`, {
    method: 'POST',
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
export function listRuntimeSkillsApi(): Promise<SkillsScanResponse> {
  return apiFetch<SkillsScanResponse>('/api/runtime/skills');
}
export function listSkillsApi(): Promise<SkillsScanResponse> {
  return listRuntimeSkillsApi();
}
export function listRuntimeConfigsApi(kind?: RuntimeConfigKind): Promise<RuntimeConfigOut[]> {
  const suffix = kind ? `?kind=${encodeURIComponent(kind)}` : '';
  return apiFetch<RuntimeConfigOut[]>(`/api/runtime/configs${suffix}`);
}
export function createRuntimeConfigApi(payload: RuntimeConfigCreate): Promise<RuntimeConfigOut> {
  return apiFetch<RuntimeConfigOut>('/api/runtime/configs', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}
export function updateRuntimeConfigApi(
  configId: string,
  payload: RuntimeConfigUpdate,
): Promise<RuntimeConfigOut> {
  return apiFetch<RuntimeConfigOut>(`/api/runtime/configs/${encodeURIComponent(configId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}
export function deleteRuntimeConfigApi(configId: string): Promise<void> {
  return apiFetch<void>(`/api/runtime/configs/${encodeURIComponent(configId)}`, {
    method: 'DELETE',
  });
}
export function rollbackSessionApi(sessionId: string): Promise<RollbackResponse> {
  return apiFetch<RollbackResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/rollback`, {
    method: 'POST',
  });
}

/* Optional Offline Eval Dashboard API (when REVERIE_ENABLE_EVAL_API=true) */
export function listEvalRunsApi(): Promise<EvalRunListItemOut[]> {
  return apiFetch<EvalRunListItemOut[]>('/api/eval/runs');
}
export function getEvalRunApi(runId: string): Promise<EvalRunDetailOut> {
  return apiFetch<EvalRunDetailOut>(`/api/eval/runs/${encodeURIComponent(runId)}`);
}
export function getEvalTaskTrajectoryApi(
  runId: string,
  taskId: string,
): Promise<EvalTaskTrajectoryOut> {
  return apiFetch<EvalTaskTrajectoryOut>(
    `/api/eval/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}`,
  );
}
