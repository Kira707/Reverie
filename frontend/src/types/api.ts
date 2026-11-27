/**
 * Backend REST & Inspector API contract types.
 * Strictly aligned with backend/schemas/{auth,projects,sessions}.py.
 */

import type { SessionEvent, UserAttachment } from './events';

export type ExecutionMode = 'standard' | 'plan' | 'goal';
export type SessionStatus = 'idle' | 'running' | 'awaiting_approval' | 'error';

/* --- Auth & Account (backend/schemas/auth.py) --- */

export interface RegisterRequest {
  username: string;
  email: string;
  password: string;
  invite_code: string;
}

export interface LoginRequest {
  username_or_email: string;
  password: string;
}

export interface UserOut {
  id: string;
  username: string;
  email: string;
  role: string;
  status: string;
  is_demo: boolean;
  expires_at: string | null;
  created_at: string;
}

export interface AuthResponse {
  user: UserOut;
  csrf_token: string;
}

export interface QuotaOut {
  quota_usd_limit: number;
  quota_usd_used: number;
  quota_usd_remaining: number;
  updated_at: string;
}

export interface ApiKeyCreate {
  provider: string;
  label: string;
  base_url: string;
  api_key: string;
  default_model: string;
  is_active?: boolean;
}

export interface ApiKeyUpdate {
  label?: string;
  base_url?: string;
  api_key?: string;
  default_model?: string;
  is_active?: boolean;
}

export interface ApiKeyOut {
  id: string;
  provider: string;
  label: string;
  base_url: string;
  masked_key: string;
  default_model: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/* --- Projects & Files (backend/schemas/projects.py) --- */

export interface ProjectCreate {
  name: string;
  description?: string;
  default_mode?: ExecutionMode;
  settings_json?: Record<string, unknown>;
  seed_demo_paper?: boolean;
}

export interface ProjectUpdate {
  name?: string;
  description?: string;
  rag_enabled?: boolean;
  default_mode?: ExecutionMode;
  settings_json?: Record<string, unknown>;
}

export interface ProjectOut {
  id: string;
  owner_id: string;
  name: string;
  description: string;
  rag_enabled: boolean;
  default_mode: string;
  settings_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface FileEntry {
  path: string;
  name: string;
  is_dir: boolean;
  size_bytes: number;
  modified_ms: number;
}

export interface FileTreeResponse {
  project_id: string;
  entries: FileEntry[];
}

export interface FilePreviewResponse {
  path: string;
  content: string;
  size_bytes: number;
  truncated: boolean;
  parsed_path: string | null;
}

export interface UploadResponse {
  path: string;
  size_bytes: number;
  parse_status: 'none' | 'queued' | 'completed' | 'failed';
  parsed_path: string | null;
}

/* --- Sessions & Inspector (backend/schemas/sessions.py) --- */

export interface SessionCreate {
  project_id: string;
  title?: string;
  mode?: ExecutionMode;
  preset_id?: string | null;
  agent_role?: string | null;
  model_overrides_json?: Record<string, unknown>;
}

export interface SessionUsageSummary {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  cost_usd: number;
  step_count: number;
  child_session_count: number;
}

export interface SessionOut {
  id: string;
  project_id: string;
  user_id: string;
  parent_id: string | null;
  forked_from_id: string | null;
  forked_at_seq: number | null;
  title: string;
  mode: string;
  status: string;
  preset_id: string | null;
  agent_role: string | null;
  step_count: number;
  total_tokens: number;
  model_overrides_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface SessionDetailOut extends SessionOut {
  usage: SessionUsageSummary;
  latest_seq: number;
}

export interface SendMessageRequest {
  content: string;
  attachments?: UserAttachment[];
  mode?: ExecutionMode;
  model_overrides?: Record<string, unknown>;
  api_key_id?: string;
}

export interface ApprovalRequest {
  approved: boolean;
  reason?: string;
}

export interface RollbackResponse {
  session_id: string;
  rolled_back_user_seq: number;
  reverted_to_seq: number;
  restored_user_text: string;
}

export interface InterruptResponse {
  session_id: string;
  interrupt_requested: boolean;
  was_active: boolean;
}

export interface EventPageResponse {
  session_id: string;
  events: SessionEvent[];
  has_more: boolean;
  next_before: number | null;
  next_after: number | null;
  total_count: number;
}

export type PromptBlockCategory =
  | 'system_core'
  | 'tools_schema'
  | 'skills_catalogue'
  | 'compaction_summary'
  | 'conversation_turn'
  | 'tail_injection';

export interface PromptBlockOut {
  id: string;
  category: PromptBlockCategory | string;
  label: string;
  role: string;
  content: string;
  seq_range: [number, number] | null;
  estimated_tokens: number;
  cached_prefix: boolean;
}

export interface StructuredPromptViewOut {
  session_id: string;
  messages: Array<Record<string, unknown>>;
  blocks: PromptBlockOut[];
  total_estimated_tokens: number;
  cached_prefix_tokens: number;
  context_window: number;
}

export interface ApiErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    details?: Record<string, unknown>;
  };
  detail?: unknown;
}
