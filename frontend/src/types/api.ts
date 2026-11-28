/**
 * Backend REST & Inspector API contract types.
 * Strictly aligned with backend/schemas/{auth,projects,sessions,kb,runtime_configs}.py.
 */

import type { GoalProgressSnapshot, RagCitation, SessionEvent, UserAttachment } from './events';

export type ExecutionMode = 'standard' | 'plan' | 'goal';
export type SessionStatus = 'idle' | 'running' | 'awaiting_approval' | 'error';

export type CitationOut = RagCitation;
export type GoalProgressOut = GoalProgressSnapshot;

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

/* --- Hybrid RAG KB (backend/schemas/kb.py) --- */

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

/* --- Runtime Skills & Configs (backend/schemas/runtime_configs.py) --- */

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

/* --- Sessions & Inspector (backend/schemas/sessions.py) --- */

export interface GoalContractPayload {
  objective: string;
  acceptance_criteria: string[];
  max_steps: number;
  max_cost_usd: number;
  max_consecutive_errors: number;
}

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
  goal_progress: GoalProgressOut | null;
}

export interface SendMessageRequest {
  content: string;
  attachments?: UserAttachment[];
  mode?: ExecutionMode;
  model_overrides?: Record<string, unknown>;
  api_key_id?: string;
  goal_contract?: GoalContractPayload;
}

export interface CompactRequest {
  keep_hint?: string;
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

/* --- Offline Benchmark Eval Dashboard (backend/schemas/eval.py) --- */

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
