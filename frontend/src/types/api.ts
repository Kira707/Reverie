/**
 * Backend V2 REST & Telemetry API contract types.
 * Strictly aligned with backend/schemas/{auth,projects,sessions,extensions,eval}.py.
 */

import type { GoalProgressSnapshot, RagCitation, SessionEvent, UserAttachment } from './events';

export type ExecutionMode = 'standard' | 'plan' | 'goal';
export type SessionStatus = 'idle' | 'running' | 'awaiting_approval' | 'error';
export type SessionTaskState = 'running' | 'unread' | 'idle';
export type ProviderProtocol = 'openai' | 'anthropic';
export type ThinkingEffort = 'off' | 'low' | 'medium' | 'high';
export type ThemePreference = 'system' | 'light' | 'dark';
export type InjectionMode = 'pull' | 'auto';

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
  max_steps: number;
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
  max_steps?: number;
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
  invite_code: string;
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

/* --- Two-Level Model Providers (backend/schemas/auth.py) --- */

export interface ProviderCreate {
  name: string;
  protocol: ProviderProtocol;
  base_url: string;
  api_key: string;
  enabled_models: string[];
  is_active?: boolean;
}

export interface ProviderUpdate {
  name?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
  enabled_models?: string[];
  is_active?: boolean;
}

export interface ProviderOut {
  id: string;
  name: string;
  protocol: ProviderProtocol;
  base_url: string;
  masked_key: string | null;
  enabled_models: string[];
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

/* Legacy API key types kept temporarily for transitional compilation */
export interface ApiKeyCreate {
  provider: string;
  protocol?: ProviderProtocol;
  label: string;
  base_url: string;
  api_key: string;
  default_model: string;
  enabled_models?: string[];
  is_active?: boolean;
}

export interface ApiKeyUpdate {
  label?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
  default_model?: string;
  enabled_models?: string[];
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
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/* --- Projects & Hierarchical File Tree (backend/schemas/projects.py) --- */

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

export interface ProjectOut {
  id: string;
  owner_id: string;
  name: string;
  description: string;
  is_default: boolean;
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

export interface FileTreeNode {
  path: string;
  name: string;
  is_dir: boolean;
  size_bytes: number;
  modified_ms: number;
  children: FileTreeNode[];
}

export interface FileTreeResponse {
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
}

export interface UploadResponse {
  path: string;
  size_bytes: number;
  parse_status: 'none' | 'queued' | 'completed' | 'failed';
  parsed_path: string | null;
}

/* --- Unified Extensions (backend/schemas/extensions.py) --- */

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

export interface McpExtensionCreate {
  name: string;
  enabled?: boolean;
  transport: 'sse' | 'stdio';
  url?: string | null;
  command?: string[];
  headers?: Record<string, string>;
  env?: Record<string, string>;
}

export interface McpExtensionUpdate {
  name?: string;
  enabled?: boolean;
  transport?: 'sse' | 'stdio';
  url?: string | null;
  command?: string[];
  headers?: Record<string, string>;
  env?: Record<string, string>;
}

export interface McpExtensionOut {
  id: string;
  name: string;
  enabled: boolean;
  transport: string;
  url: string | null;
  command: string[];
  headers: Record<string, string>;
  env: Record<string, string>;
  created_at: string;
  updated_at: string;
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

/* Legacy runtime config & KB types retained temporarily until Step 4 cleanup */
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
export interface SkillItemOut {
  name: string;
  description: string;
  mode: string;
  triggers: string[];
  source_path: string;
  scripts: string[];
  references: string[];
}
export interface SkillDiagnosticOut {
  path: string;
  line_no: number;
  message: string;
}
export interface SkillsScanResponse {
  skills: SkillItemOut[];
  diagnostics: SkillDiagnosticOut[];
}
export type RuntimeConfigKind = 'character' | 'preset' | 'lorebook' | 'mcp_server';
export interface RuntimeConfigCreate {
  kind: RuntimeConfigKind;
  name: string;
  is_public?: boolean;
  enabled?: boolean;
  payload?: Record<string, unknown>;
}
export interface RuntimeConfigUpdate {
  name?: string;
  is_public?: boolean;
  enabled?: boolean;
  payload?: Record<string, unknown>;
}
export interface RuntimeConfigOut {
  id: string;
  owner_id: string;
  kind: RuntimeConfigKind | string;
  name: string;
  is_public: boolean;
  enabled: boolean;
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

/* --- Sessions, Telemetry Status & Turn Trace (backend/schemas/sessions.py) --- */

export interface GoalContractPayload {
  objective: string;
  acceptance_criteria: string[];
  max_steps: number;
  max_cost_usd: number;
  max_consecutive_errors: number;
}

export interface SessionCreate {
  project_id?: string | null;
  title?: string;
  mode?: ExecutionMode;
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

export interface SessionDetailOut extends SessionOut {
  usage: SessionUsageSummary;
  latest_seq: number;
  goal_progress: GoalProgressOut | null;
}

export interface SendMessageRequest {
  content: string;
  attachments?: UserAttachment[];
  mode?: ExecutionMode;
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
  task_state: SessionTaskState;
  provider_id: string | null;
  model_id: string | null;
  thinking_effort: ThinkingEffort | null;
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
}

export interface TurnTraceOut {
  session_id: string;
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

/* --- Offline Eval Dashboard Types (kept for optional /eval route compatibility) --- */

export interface EvalEnvStampOut {
  mode: string;
  model_id: string;
  system_prompt_sha256: string;
  tools_sha256: string;
  corpus_sha256: string;
  combined_hash: string;
}

export interface EvalPricingOut {
  model_pattern: string;
  currency: string;
  input_per_1m_cny: number;
  cached_input_per_1m_cny: number;
  output_per_1m_cny: number;
  cny_per_usd: number;
}

export interface EvalArmMetricsOut {
  accuracy: number;
  em_accuracy: number;
  gold_doc_recall: number;
  avg_steps: number;
  avg_latency_ms: number;
  avg_tokens: number;
  cache_hit_rate: number;
  avg_cost_cny: number;
  avg_cost_usd: number;
  total_cost_cny: number;
  total_cost_usd: number;
}

export interface EvalBootstrapCIOut {
  g1_mean: number;
  g1_ci_low: number;
  g1_ci_high: number;
  g2_mean: number;
  g2_ci_low: number;
  g2_ci_high: number;
  delta_mean: number;
  delta_ci_low: number;
  delta_ci_high: number;
  p_value: number;
  n_resamples: number;
}

export interface EvalMetricComparisonOut extends EvalBootstrapCIOut {
  metric: string;
  label: string;
  unit: string;
}

export interface EvalFailureBucketOut {
  unretrieved_gold: number;
  reasoning_error: number;
  step_exhausted: number;
  total_failed: number;
}

export type EvalFailureCategory =
  | 'none'
  | 'unretrieved_gold'
  | 'reasoning_error'
  | 'step_exhausted';

export type EvalOutcomeTag = 'g2_win' | 'g2_loss' | 'both_correct' | 'both_wrong';

export interface EvalArmTaskSummaryOut {
  final_answer: string;
  em_correct: boolean;
  judge_correct: boolean;
  judge_reason: string;
  correct: boolean;
  gold_recalled: boolean;
  gold_recall_ratio: number;
  retrieved_doc_ids: string[];
  failure_category: EvalFailureCategory;
  stop_reason: string;
  steps: number;
  latency_ms: number;
  prompt_tokens: number;
  cached_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_cny: number;
  cost_usd: number;
}

export interface EvalTaskRowOut {
  task_id: string;
  query: string;
  gold_answer: string;
  gold_doc_ids: string[];
  outcome_tag: EvalOutcomeTag;
  g1: EvalArmTaskSummaryOut;
  g2: EvalArmTaskSummaryOut;
}

export interface EvalRunListItemOut {
  run_id: string;
  created_at: string;
  dataset: string;
  model_id: string;
  runtime_mode: string;
  num_tasks: number;
  num_docs: number;
  canary_protected: boolean;
  redacted: boolean;
  has_trajectories: boolean;
  env_stamp_hash: string;
  g1_accuracy: number;
  g2_accuracy: number;
  accuracy_delta: number;
  g1_gold_recall: number;
  g2_gold_recall: number;
  total_cost_cny: number;
  total_cost_usd: number;
}

export interface EvalRunDetailOut {
  run_id: string;
  created_at: string;
  dataset: string;
  canary_protected: boolean;
  redacted: boolean;
  has_trajectories: boolean;
  num_tasks: number;
  num_docs: number;
  model_id: string;
  runtime_mode: string;
  env_stamp: EvalEnvStampOut;
  pricing: EvalPricingOut;
  arms: Record<string, EvalArmMetricsOut>;
  paired_bootstrap_accuracy: EvalBootstrapCIOut;
  metric_comparisons: EvalMetricComparisonOut[];
  failure_attribution: Record<string, EvalFailureBucketOut>;
  outcome_counts: Record<string, number>;
  tasks: EvalTaskRowOut[];
}

export interface EvalTaskTrajectoryOut {
  run_id: string;
  task_id: string;
  task_summary: EvalTaskRowOut;
  env_stamps: Record<string, EvalEnvStampOut>;
  g1_events: SessionEvent[];
  g2_events: SessionEvent[];
}
