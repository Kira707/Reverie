/**
 * Unified REST API client with automatic double-submit CSRF headers,
 * cookie credentials, domain error parsing, and 401 notification hook.
 */

import type {
  ApiErrorEnvelope,
  ApiKeyCreate,
  ApiKeyOut,
  ApiKeyUpdate,
  AuthResponse,
  CompactRequest,
  CompactResponse,
  EvalRunDetailOut,
  EvalRunListItemOut,
  EvalTaskTrajectoryOut,
  EventPageResponse,
  FilePreviewResponse,
  FileTreeResponse,
  InterruptResponse,
  KBIndexResponse,
  KBSearchRequest,
  KBSearchResponse,
  LoginRequest,
  ProjectCreate,
  ProjectOut,
  ProjectUpdate,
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
  SkillsScanResponse,
  StructuredPromptViewOut,
  UploadResponse,
  UserOut,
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

export function readCookie(name: string): string | null {
  if (typeof document === 'undefined' || !document.cookie) {
    return null;
  }
  const encodedName = `${encodeURIComponent(name)}=`;
  const parts = document.cookie.split(';');
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(encodedName)) {
      return decodeURIComponent(trimmed.slice(encodedName.length));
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

/* --- Account & BYOK API --- */

export function getQuotaApi(): Promise<QuotaOut> {
  return apiFetch<QuotaOut>('/api/account/quota');
}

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

/* --- Projects, Files & Hybrid RAG KB API --- */

export function listProjectsApi(): Promise<ProjectOut[]> {
  return apiFetch<ProjectOut[]>('/api/projects');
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

export function uploadProjectFileApi(
  projectId: string,
  file: File,
  relPath?: string,
  awaitParse = false,
): Promise<UploadResponse> {
  const form = new FormData();
  form.append('file', file);
  if (relPath) {
    form.append('path', relPath);
  }
  const suffix = awaitParse ? '?await_parse=true' : '';
  return apiFetch<UploadResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/files${suffix}`,
    {
      method: 'POST',
      body: form,
    },
  );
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

export function deleteProjectFileApi(projectId: string, filePath: string): Promise<void> {
  const qs = new URLSearchParams({ path: filePath });
  return apiFetch<void>(
    `/api/projects/${encodeURIComponent(projectId)}/files?${qs.toString()}`,
    { method: 'DELETE' },
  );
}

export function getProjectFileDownloadUrl(projectId: string, filePath: string): string {
  const qs = new URLSearchParams({ path: filePath });
  return `/api/projects/${encodeURIComponent(projectId)}/files/download?${qs.toString()}`;
}

export function getProjectArchiveUrl(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/files/archive`;
}

export function indexProjectKbApi(projectId: string): Promise<KBIndexResponse> {
  return apiFetch<KBIndexResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/kb/index`,
    { method: 'POST' },
  );
}

export function searchProjectKbApi(
  projectId: string,
  payload: KBSearchRequest,
): Promise<KBSearchResponse> {
  return apiFetch<KBSearchResponse>(
    `/api/projects/${encodeURIComponent(projectId)}/kb/search`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

/* --- Runtime Skills & Configs API --- */

export function listRuntimeSkillsApi(): Promise<SkillsScanResponse> {
  return apiFetch<SkillsScanResponse>('/api/runtime/skills');
}

export function listRuntimeConfigsApi(kind?: RuntimeConfigKind): Promise<RuntimeConfigOut[]> {
  const qs = kind ? `?kind=${encodeURIComponent(kind)}` : '';
  return apiFetch<RuntimeConfigOut[]>(`/api/runtime/configs${qs}`);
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

/* --- Sessions & Inspector API --- */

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
  return apiFetch<RollbackResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/rollback`,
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
  if (params?.conversation_only) qs.set('conversation_only', 'true');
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

/* --- Offline Eval Dashboard API (backend/routers/eval.py) --- */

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
