/**
 * Backend Frozen REST & Telemetry API contract types (`main@afeea86`).
 * Strictly aligned with backend/schemas/{auth,projects,sessions,extensions,kb}.py.
 */

import type {
  GoalProgressSnapshot,
  InteractionQuestion,
  PlanPhase,
  RagCitation,
  SessionEvent,
  ToolSource,
  UserAttachment,
} from './events';

export type { InteractionQuestion };

export type ExecutionMode = 'standard' | 'plan' | 'goal';
export type ApprovalMode = 'confirm_mutations' | 'auto_edit' | 'auto_all';
export type SessionStatus =
  | 'idle'
  | 'running'
  | 'awaiting_approval'
  | 'awaiting_input'
  | 'error';
export type SessionTaskState = 'running' | 'unread' | 'idle';
export type ProviderProtocol = 'openai' | 'anthropic';
export type ThinkingEffort = 'off' | 'low' | 'medium' | 'high';
export type ThemePreference = 'system' | 'light' | 'dark';
export type InjectionMode = 'pull' | 'auto';
export type WebSearchProvider = 'bocha' | 'tavily' | 'searxng' | 'exa' | 'bing_cn' | 'ddg_lite';
export type ParseStatus = 'none' | 'queued' | 'ready' | 'failed';
export type PreviewKind = 'text' | 'markdown' | 'pdf' | 'image' | 'csv' | 'html' | 'binary';
export type McpTransport = 'stdio' | 'sse' | 'streamable_http';

export const MCP_SECRET_MASK = '••••••••';

export type CitationOut = RagCitation;
export type GoalProgressOut = GoalProgressSnapshot;

/* --- Auth, Profile, Settings & Quota (backend/schemas/auth.py) --- */

export interface UserPreferencesOut {
  theme: ThemePreference;
  language: string;
  default_provider_id: string;
  default_model_id: string;
  default_thinking_effort: ThinkingEffort;
  auto_approve_writes: boolean;
  auto_approve_exec: boolean;
  auto_compact: boolean;
  memory_enabled: boolean;
  memory_auto_suggest: boolean;
  max_steps: number | null;
  searxng_url: string | null;
}

export interface UserSettingsUpdate {
  theme?: ThemePreference;
  language?: string;
  default_provider_id?: string;
  default_model_id?: string;
  default_thinking_effort?: ThinkingEffort;
  auto_approve_writes?: boolean;
  auto_approve_exec?: boolean;
  auto_compact?: boolean;
  memory_enabled?: boolean;
  memory_auto_suggest?: boolean;
  max_steps?: number | null;
  searxng_url?: string | null;
  /** Write-only credentials; pass null to clear an account-level override. */
  bocha_api_key?: string | null;
  tavily_api_key?: string | null;
  exa_api_key?: string | null;
}

export type MemoryScope = 'user' | 'project';

export interface MemoryEntryOut {
  id: string;
  project_id: string | null;
  scope: MemoryScope;
  status: 'active' | 'paused';
  content: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface MemoryProposalOut {
  id: string;
  session_id: string | null;
  turn_id: string;
  project_id: string | null;
  scope: MemoryScope;
  origin: 'tool' | 'background';
  content: string;
  created_at: string;
}

export interface MemoryOut {
  entries: MemoryEntryOut[];
  pending: MemoryProposalOut[];
}

export interface MemoryUpdate {
  version: number;
  content?: string;
  status?: 'active' | 'paused' | 'forgotten';
}

export type MemoryReviewAction = 'remember' | 'ignore';

export interface WorkspaceInstructionOut {
  provenance: 'authored' | 'external';
  state: 'absent' | 'pending' | 'applied' | 'disabled' | 'unavailable';
  rel_path: 'REVERIE.md' | 'AGENTS.md' | 'CLAUDE.md' | null;
  content_hash: string | null;
}

export interface WorkspaceInstructionUpdate {
  action: 'enable' | 'disable';
  rel_path: NonNullable<WorkspaceInstructionOut['rel_path']>;
  content_hash: string;
}

export interface WebSearchProbeRequest {
  provider: WebSearchProvider;
}

export interface WebSearchProbeOut {
  provider: WebSearchProvider;
  reachable: boolean;
  status: string;
}

export interface ProfileUpdate {
  display_name?: string;
  avatar_url?: string | null;
}

export interface RegisterRequest {
  username: string;
  display_name?: string;
  email: string;
  password: string;
  invite_code?: string | null;
}

export interface LoginRequest {
  username_or_email: string;
  password: string;
}

export interface UserOut {
  id: string;
  username: string;
  display_name: string;
  avatar_url: string | null;
  email: string;
  role: string;
  status: string;
  is_demo: boolean;
  preferences: UserPreferencesOut;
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

/* --- Two-Level Model Providers & 1M Capabilities (backend/schemas/auth.py) --- */

export interface ModelCapabilityOverride {
  context_window?: number | null;
  max_output_tokens?: number | null;
  auto_compact_soft_tokens?: number | null;
}

export interface ProviderCreate {
  name: string;
  protocol: ProviderProtocol;
  base_url: string;
  api_key: string;
  enabled_models: string[];
  model_capabilities?: Record<string, ModelCapabilityOverride>;
  is_active?: boolean;
}

export interface ProviderUpdate {
  name?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
  enabled_models?: string[];
  model_capabilities?: Record<string, ModelCapabilityOverride>;
  is_active?: boolean;
}

export interface ProviderOut {
  id: string;
  name: string;
  protocol: ProviderProtocol;
  base_url: string;
  masked_key: string | null;
  enabled_models: string[];
  model_capabilities: Record<string, ModelCapabilityOverride>;
  is_active: boolean;
  is_builtin: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface ProvidersListResponse {
  providers: ProviderOut[];
}

export interface DiscoverModelsRequest {
  provider_id?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
}

export interface DiscoveredModelOut {
  id: string;
  owned_by: string;
}

export interface DiscoverModelsResponse {
  reachable: boolean;
  protocol: ProviderProtocol;
  latency_ms: number;
  models: DiscoveredModelOut[];
  error: string | null;
}

/* Legacy API key types kept for backend migration compatibility */
export interface ApiKeyCreate {
  provider: string;
  protocol?: ProviderProtocol;
  label: string;
  base_url: string;
  api_key: string;
  default_model: string;
  enabled_models?: string[];
  model_capabilities?: Record<string, ModelCapabilityOverride>;
  is_active?: boolean;
}

export interface ApiKeyUpdate {
  label?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
  default_model?: string;
  enabled_models?: string[];
  model_capabilities?: Record<string, ModelCapabilityOverride>;
  is_active?: boolean;
}

export interface ApiKeyOut {
  id: string;
  provider: string;
  protocol?: ProviderProtocol;
  label: string;
  base_url: string;
  masked_key: string;
  default_model: string;
  enabled_models?: string[];
  model_capabilities?: Record<string, ModelCapabilityOverride>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/* --- Projects, File Tree, Inline Edit & PDF Preview (backend/schemas/projects.py) --- */

export interface ProjectCreate {
  name: string;
  description?: string;
  default_mode?: ExecutionMode;
  settings_json?: Record<string, unknown>;
  seed_demo_paper?: boolean;
  is_default?: boolean;
}

export interface ProjectUpdate {
  name?: string;
  description?: string;
  rag_enabled?: boolean;
  default_mode?: ExecutionMode;
  settings_json?: Record<string, unknown>;
}

export type ProjectSkillStatus = 'experimental' | 'active' | 'disabled';

export interface ProjectSkillOut {
  name: string;
  description: string;
  path: string;
  status: ProjectSkillStatus;
  revision: string;
  document_sha256: string;
  resources: string[];
}

export interface ProjectSkillsOut {
  skills: ProjectSkillOut[];
  diagnostics: string[];
}

export interface ProjectOut {
  id: string;
  owner_id: string;
  name: string;
  description: string;
  is_default: boolean;
  rag_enabled: boolean;
  files_revision: number;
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
  parse_status: ParseStatus;
}

export interface FileTreeNode {
  path: string;
  name: string;
  is_dir: boolean;
  size_bytes: number;
  modified_ms: number;
  parse_status: ParseStatus;
  is_example?: boolean;
  children: FileTreeNode[];
}

export interface FileTreeResponse {
  files_revision: number;
  project_id: string;
  tree: FileTreeNode[];
  entries: FileEntry[];
}

export interface FileCreateRequest {
  path: string;
  is_dir: boolean;
  content?: string;
}

export interface FileRenameRequest {
  old_path: string;
  new_path: string;
}

export interface FilePreviewResponse {
  path: string;
  content: string;
  size_bytes: number;
  truncated: boolean;
  parsed_path: string | null;
  preview_kind: PreviewKind;
  editable: boolean;
  etag: string;
  inline_url: string | null;
  parse_status: ParseStatus;
  parse_error: string | null;
  parsed_content: string | null;
  first_line?: number | null;
  last_line?: number | null;
  total_lines?: number | null;
}

export interface FileUpdateRequest {
  path: string;
  content: string;
  expected_etag?: string | null;
}

export interface FileUpdateResponse {
  path: string;
  size_bytes: number;
  modified_ms: number;
  etag: string;
  files_revision: number;
}

export interface UploadResponse {
  path: string;
  size_bytes: number;
  parse_status: ParseStatus;
  parsed_path: string | null;
  parse_error: string | null;
}

/* --- Project Hybrid RAG Knowledge Base (backend/schemas/kb.py) --- */

export interface KBStatusResponse {
  enabled: boolean;
  active_generation: number;
  docs_count: number;
  chunks_count: number;
}

export interface KBIndexRequest {
  mode?: 'incremental' | 'rebuild';
}

export interface KBIndexResponse {
  project_id: string;
  docs_indexed: number;
  chunks_indexed: number;
  rag_enabled: boolean;
}

export interface KBSearchRequest {
  query: string;
  top_k?: number;
}

export interface KBSearchResponse {
  project_id: string;
  query: string;
  citations: CitationOut[];
}

/* --- Unified Extensions & 3-Transport MCP (backend/schemas/extensions.py) --- */

export interface SkillExtensionCreate {
  name: string;
  description?: string;
  content: string;
  enabled?: boolean;
  injection_mode?: InjectionMode;
  triggers?: string[];
}

export interface SkillExtensionUpdate {
  name?: string;
  description?: string;
  content?: string;
  enabled?: boolean;
  injection_mode?: InjectionMode;
  triggers?: string[];
}

export interface SkillExtensionOut {
  id: string;
  name: string;
  description: string;
  content: string;
  enabled: boolean;
  injection_mode: InjectionMode;
  triggers: string[];
  is_builtin: boolean;
  is_overridden: boolean;
  scripts: string[];
  references: string[];
  estimated_tokens: number;
  updated_at: string | null;
}

export type McpExtensionCreate =
  | {
      name: string;
      enabled?: boolean;
      transport: 'stdio';
      command: string;
      args?: string[];
      cwd?: string | null;
      env?: Record<string, string>;
    }
  | {
      name: string;
      enabled?: boolean;
      transport: 'sse' | 'streamable_http';
      url: string;
      headers?: Record<string, string>;
    };

export interface McpExtensionUpdate {
  name?: string;
  enabled?: boolean;
  transport?: McpTransport;
  url?: string | null;
  command?: string | null;
  args?: string[];
  cwd?: string | null;
  headers?: Record<string, string | null>;
  env?: Record<string, string | null>;
  confirm_header_reuse?: boolean;
}

export interface McpExtensionOut {
  id: string;
  name: string;
  enabled: boolean;
  transport: McpTransport;
  url: string | null;
  command: string | null;
  args: string[];
  cwd: string | null;
  headers: Record<string, string>;
  env: Record<string, string>;
  created_at: string;
  updated_at: string;
}

export interface McpConnectionTestOut {
  status: 'ok' | 'failed';
  transport: McpTransport;
  elapsed_ms: number;
  tools: string[];
  stage: string | null;
  error_code: string | null;
  message: string | null;
}

export interface PresetExtensionCreate {
  name: string;
  kind: 'preset' | 'character';
  enabled?: boolean;
  system_prompt?: string;
  description?: string;
  personality?: string;
  scenario?: string;
  first_message?: string;
  extra?: Record<string, unknown>;
}

export interface PresetExtensionUpdate {
  name?: string;
  enabled?: boolean;
  system_prompt?: string;
  description?: string;
  personality?: string;
  scenario?: string;
  first_message?: string;
  extra?: Record<string, unknown>;
}

export interface PresetExtensionOut {
  id: string;
  name: string;
  kind: 'preset' | 'character';
  enabled: boolean;
  system_prompt: string;
  description: string;
  personality: string;
  scenario: string;
  first_message: string;
  estimated_tokens: number;
  created_at: string;
  updated_at: string;
}

export interface LorebookExtensionCreate {
  name: string;
  content: string;
  enabled?: boolean;
  injection_mode?: InjectionMode;
  always_inject?: boolean;
  keywords?: string[];
  priority?: number;
  case_sensitive?: boolean;
  is_regex?: boolean;
}

export interface LorebookExtensionUpdate {
  name?: string;
  content?: string;
  enabled?: boolean;
  injection_mode?: InjectionMode;
  always_inject?: boolean;
  keywords?: string[];
  priority?: number;
  case_sensitive?: boolean;
  is_regex?: boolean;
}

export interface LorebookExtensionOut {
  id: string;
  name: string;
  content: string;
  enabled: boolean;
  injection_mode: InjectionMode;
  always_inject: boolean;
  keywords: string[];
  priority: number;
  case_sensitive: boolean;
  is_regex: boolean;
  estimated_tokens: number;
  created_at: string;
  updated_at: string;
}

export interface TokenBudgetItemOut {
  id: string;
  category: 'skill' | 'lorebook' | 'preset';
  name: string;
  injection_mode: string;
  estimated_tokens: number;
}

export interface ExtensionTokenEstimateOut {
  total_auto_injected_tokens: number;
  skill_auto_tokens: number;
  lorebook_auto_tokens: number;
  items: TokenBudgetItemOut[];
}

export interface ExtensionsOverviewOut {
  skills: SkillExtensionOut[];
  mcps: McpExtensionOut[];
  presets: PresetExtensionOut[];
  lorebooks: LorebookExtensionOut[];
  token_estimate: ExtensionTokenEstimateOut;
}

/* --- Sessions, Interactions, Telemetry Status & Turn Trace (backend/schemas/sessions.py) --- */

export interface GoalContractPayload {
  objective: string;
  acceptance_criteria: string[];
  max_steps: number | null;
  max_cost_usd: number | null;
  max_consecutive_errors: number;
}

export interface SessionCreate {
  project_id?: string | null;
  title?: string;
  mode?: ExecutionMode;
  approval_mode?: ApprovalMode;
  preset_id?: string | null;
  agent_role?: string | null;
  provider_id?: string | null;
  model_id?: string | null;
  thinking_effort?: ThinkingEffort | null;
  model_overrides_json?: Record<string, unknown>;
}

export interface SessionUpdate {
  title?: string;
  is_pinned?: boolean;
  has_unread?: boolean;
  mode?: ExecutionMode;
  approval_mode?: ApprovalMode;
  preset_id?: string | null;
  provider_id?: string | null;
  model_id?: string | null;
  thinking_effort?: ThinkingEffort | null;
}

export interface DuplicateSessionRequest {
  title?: string;
}

export interface SessionUsageSummary {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
  step_count: number;
  child_session_count: number;
}

export interface SessionSearchHit {
  session_id: string;
  project_id: string;
  project_name: string;
  title: string;
  updated_at: string;
  source: 'title' | 'user' | 'assistant';
  snippet: string;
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
  approval_mode: ApprovalMode;
  status: SessionStatus | string;
  task_state: SessionTaskState;
  is_pinned: boolean;
  has_unread: boolean;
  preset_id: string | null;
  agent_role: string | null;
  provider_id: string | null;
  model_id: string | null;
  thinking_effort: ThinkingEffort | null;
  step_count: number;
  total_tokens: number;
  model_overrides_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface ProjectWithSessionsOut extends ProjectOut {
  sessions: SessionOut[];
}

export interface ProjectTreeResponse {
  projects: ProjectWithSessionsOut[];
}

export type FeedbackCategory = 'fact_or_citation' | 'clarification' | 'tool_retry' | 'memory_preference' | 'delivery_quality';

export interface MessageFeedbackCreate {
  turn_id: string;
  head_seq: number;
  category: FeedbackCategory;
  expectation: string;
}

export interface MessageFeedbackReceipt extends MessageFeedbackCreate {
  recorded: true;
  feedback_id: string;
}

export interface SessionDetailOut extends SessionOut {
  parent_title?: string | null;
  usage: SessionUsageSummary;
  latest_seq: number;
  goal_progress: GoalProgressOut | null;
  feedback: MessageFeedbackReceipt[];
}

export interface SendMessageRequest {
  content: string;
  attachments?: UserAttachment[];
  mode?: ExecutionMode;
  approval_mode?: ApprovalMode;
  provider_id?: string;
  model_id?: string;
  thinking_effort?: ThinkingEffort;
  model_overrides?: Record<string, unknown>;
  api_key_id?: string;
  goal_contract?: GoalContractPayload;
}

export interface QuickStartRequest extends SendMessageRequest {
  project_id?: string;
  title?: string;
  preset_id?: string;
}

export interface CompactRequest {
  keep_hint?: string;
  provider_id?: string;
  model_id?: string;
  api_key_id?: string;
}

export interface CompactResponse {
  session_id: string;
  compacted: boolean;
  tier: 'none' | 'l1' | 'l2';
  covers_to_seq: number;
  pruned_count: number;
  estimated_saved_tokens: number;
  summary: string;
}

export interface ApprovalRequest {
  approved: boolean;
  reason?: string;
}

export type ResolveInteractionRequest =
  | {
      kind: 'approval';
      resolution: 'approved' | 'denied';
      payload?: { reason: string } | null;
    }
  | {
      kind: 'question';
      resolution: 'answered' | 'skipped';
      payload?: { answers: Record<string, string | string[]> } | null;
    };

export interface PendingInteractionOut {
  suspension_id: string;
  kind: 'approval' | 'question';
  call_id: string;
  turn_id: string;
  mode_epoch_id: string | null;
  questions: InteractionQuestion[] | null;
  name: string | null;
  arguments: string | null;
  reason: string | null;
  effective_permission: string | null;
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

export interface ContextTelemetryOut {
  used_tokens: number;
  limit_tokens: number;
  usage_ratio: number;
  cached_tokens: number;
  cache_hit_rate: number;
  prefix_cached_tokens: number;
}

export interface SessionStatusOut {
  session_id: string;
  mode: string;
  approval_mode: ApprovalMode;
  status: SessionStatus;
  pending_interaction: PendingInteractionOut | null;
  task_state: SessionTaskState;
  provider_id: string | null;
  model_id: string | null;
  thinking_effort: ThinkingEffort | null;
  context_window: number;
  auto_compact_soft_tokens: number;
  context: ContextTelemetryOut;
  session_usage: SessionUsageSummary;
  quota: QuotaOut;
}

export interface TurnSummaryOut {
  turn_index: number;
  user_seq: number;
  end_seq: number;
  user_preview: string;
  model_id: string;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
}

export interface TurnTraceBlockOut {
  id: string;
  role: string;
  kind: string;
  title: string;
  content: string;
  estimated_tokens: number;
  cache_hit: boolean;
  trust_level?: PromptTrustLevel | null;
  source?: ToolSource | null;
  plan_phase?: PlanPhase | null;
  context_source?: 'memory' | 'workspace_instruction' | null;
  context_key?: string | null;
  context_version?: number | string | null;
}

export type PromptTrustLevel =
  | 'system_core'
  | 'runtime_control'
  | 'user_direct'
  | 'delegated_instruction'
  | 'external_data'
  | 'generated_summary'
  | 'tool_result';

export interface TurnTraceOut {
  session_id: string;
  schema_status: 'available' | 'unavailable';
  effective_tools: Array<Record<string, unknown>>;
  turn_index: number;
  user_seq: number;
  model_id: string;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
  blocks: TurnTraceBlockOut[];
}

export type PromptBlockCategory =
  | 'system_core'
  | 'tools_schema'
  | 'skills_catalogue'
  | 'compaction_summary'
  | 'conversation_turn'
  | 'tail_injection';

export interface PromptBlockOut {
  context_source?: 'memory' | 'workspace_instruction' | null;
  context_key?: string | null;
  context_version?: number | string | null;
  id: string;
  category: PromptBlockCategory | string;
  label: string;
  role: string;
  content: string;
  seq_range: [number, number] | null;
  estimated_tokens: number;
  cached_prefix: boolean;
  trust_level?: PromptTrustLevel | null;
  source?: ToolSource | null;
  plan_phase?: PlanPhase | null;
}

export interface StructuredPromptViewOut {
  session_id: string;
  schema_status: 'available' | 'unavailable';
  effective_tools: Array<Record<string, unknown>>;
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
