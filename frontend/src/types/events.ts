/**
 * Strict discriminated union for all 26 canonical Reverie SessionEvent types.
 * Strictly aligned with frozen backend `afeea86` (backend/reverie_runtime/events.py).
 */

export const EVENT_TYPES = {
  // 1. Session lifecycle
  SESSION_START: 'session/start',
  SESSION_FORKED: 'session/forked',
  CONFIG_SNAPSHOT: 'config/snapshot',
  // 2. Turn & step lifecycle
  TURN_START: 'turn/start',
  TURN_END: 'turn/end',
  TURN_ROLLED_BACK: 'turn/rolled_back',
  STEP_START: 'step/start',
  STEP_END: 'step/end',
  // 3. Model interaction
  USER_MESSAGE: 'user/message',
  ASSISTANT_CHUNK: 'assistant/chunk',
  ASSISTANT_MESSAGE: 'assistant/message',
  LLM_USAGE: 'llm/usage',
  // 4. Tool & subagent coordination
  TOOL_CALL: 'tool/call',
  TOOL_APPROVAL: 'tool/approval',
  TOOL_RESULT: 'tool/result',
  SUBAGENT_START: 'subagent/start',
  SUBAGENT_PROGRESS: 'subagent/progress',
  SUBAGENT_END: 'subagent/end',
  // 5. Context evolution
  CONTEXT_INJECTED: 'context/injected',
  COMPACTION_SUMMARY: 'compaction/summary',
  // 6. Control, interactions & error
  MODE_CHANGED: 'mode/changed',
  PLAN_APPROVED: 'plan/approved',
  AGENT_INTERRUPT: 'agent/interrupt',
  AGENT_ERROR: 'agent/error',
  INTERACTION_QUESTION: 'interaction/question',
  INTERACTION_RESOLVED: 'interaction/resolved',
  INTERACTION_CONSUMED: 'interaction/consumed',
  GOAL_COMPLETION: 'goal/completion',
} as const;

export type EventType = (typeof EVENT_TYPES)[keyof typeof EVENT_TYPES];

export type PlanPhase = 'plan_drafting' | 'plan_approved';

export interface ToolSourceLocation {
  doc_name?: string;
  parsed_path?: string;
  page_no?: number | null;
  start_line?: number;
  end_line?: number;
}

export interface ToolSource extends ToolSourceLocation {
  source_kind: 'runtime' | 'web_search' | 'web_fetch' | 'mcp' | 'document' | 'workspace' | 'command_output' | 'subagent';
  runtime_status?: string;
  project_skill_revision?: string;
  final_url?: string;
  saved_path?: string;
  saved_sha256?: string;
  provider?: string;
  urls?: string[];
  server?: string;
  tool?: string;
  path?: string;
  original_path?: string;
  next_start_line?: number;
  directory?: boolean;
  start_page?: number;
  end_page?: number;
  locations?: ToolSourceLocation[];
}

export type EventFilterCategory =
  | 'session_config'
  | 'turn_step'
  | 'model'
  | 'tool_subagent'
  | 'context_control';

export type UsagePurpose = 'step' | 'compaction' | 'subagent' | 'goal_report' | 'error_report' | 'memory_discovery' | 'title';

export interface InteractionQuestion {
  id: string;
  question: string;
  options: string[];
  multi_select: boolean;
  allow_free_text: boolean;
}

export interface UserAttachment {
  name?: string;
  path?: string;
  size_bytes?: number;
  [key: string]: unknown;
}

export interface OpenAIToolCall {
  id: string;
  type?: 'function';
  function?: {
    name: string;
    arguments: string;
  };
  name?: string;
  arguments?: string;
}

export interface ToolArtifact {
  path?: string;
  name?: string;
  kind?: string;
  [key: string]: unknown;
}

export interface RagCitation {
  chunk_id: string;
  doc_name: string;
  page_no: number | null;
  parsed_path: string;
  start_line: number;
  end_line: number;
  snippet: string;
  vector_score: number;
  fts_score: number;
  rrf_score: number;
  rerank_score: number;
}

export interface GoalProgressSnapshot {
  steps_used: number;
  max_steps: number | null;
  cost_usd: number;
  max_cost_usd: number | null;
  consecutive_errors: number;
  max_consecutive_errors: number;
  completed: boolean;
  tripped_breaker: string | null;
}

export interface SessionEventBase<T extends EventType, D> {
  seq: number;
  type: T;
  time_ms: number;
  data: D;
}

export type SessionStartEvent = SessionEventBase<
  typeof EVENT_TYPES.SESSION_START,
  {
    mode?: string;
    project_id?: string;
    parent_id?: string | null;
    agent_role?: string | null;
    session?: Record<string, unknown>;
  }
>;

export type SessionForkedEvent = SessionEventBase<
  typeof EVENT_TYPES.SESSION_FORKED,
  {
    from_session_id: string;
    at_seq: number;
  }
>;

export type ConfigSnapshotEvent = SessionEventBase<
  typeof EVENT_TYPES.CONFIG_SNAPSHOT,
  {
    system_prompt: string;
    tools_hash: string;
    mode: string;
    spotlight_version?: number;
  }
>;

export type TurnStartEvent = SessionEventBase<
  typeof EVENT_TYPES.TURN_START,
  {
    turn_id: string;
    mode: string;
    mode_epoch_id?: string | null;
    plan_phase?: PlanPhase;
  }
>;

export type TurnEndEvent = SessionEventBase<
  typeof EVENT_TYPES.TURN_END,
  {
    turn_id: string;
    stop_reason: string;
    outcome?: 'completed' | 'interrupted' | 'blocked' | 'incomplete' | 'error' | string;
    finish_reason?: string | null;
    truncated?: boolean;
    mode_epoch_id?: string | null;
    goal_progress?: GoalProgressSnapshot;
  }
>;

export type TurnRolledBackEvent = SessionEventBase<
  typeof EVENT_TYPES.TURN_ROLLED_BACK,
  {
    target_user_seq: number;
    reverted_to_seq: number;
  }
>;

export type StepStartEvent = SessionEventBase<
  typeof EVENT_TYPES.STEP_START,
  {
    step: number;
  }
>;

export type StepEndEvent = SessionEventBase<
  typeof EVENT_TYPES.STEP_END,
  {
    step: number;
    stopped: boolean;
    turn_id?: string;
    suspended?: boolean;
    failed_batch?: boolean;
    goal_progress?: GoalProgressSnapshot;
  }
>;

export type UserMessageEvent = SessionEventBase<
  typeof EVENT_TYPES.USER_MESSAGE,
  {
    content: string;
    attachments?: UserAttachment[];
    is_synthetic?: boolean;
    turn_id?: string;
  }
>;

export type AssistantChunkEvent = SessionEventBase<
  typeof EVENT_TYPES.ASSISTANT_CHUNK,
  {
    delta?: string;
    reasoning_delta?: string;
  }
>;

export type AssistantMessageEvent = SessionEventBase<
  typeof EVENT_TYPES.ASSISTANT_MESSAGE,
  {
    content: string | null;
    reasoning?: string | null;
    tool_calls?: OpenAIToolCall[];
    finish_reason?: string | null;
    turn_id?: string;
  }
>;

export type LlmUsageEvent = SessionEventBase<
  typeof EVENT_TYPES.LLM_USAGE,
  {
    usage_id?: string;
    turn_id?: string;
    mode_epoch_id?: string | null;
    purpose?: UsagePurpose;
    model: string;
    model_id?: string;
    prompt_tokens: number;
    completion_tokens: number;
    cached_tokens: number;
    total_tokens: number;
    cost_usd: number;
    request_seq?: number | null;
    failed?: boolean;
    usage_available?: boolean;
    error_kind?: string;
  }
>;

export type ToolCallEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_CALL,
  {
    tool_call_id: string;
    name: string;
    arguments: string;
    batch_seq?: number;
    read_wave_start?: number;
    read_wave_size?: number;
    subagent_wave_size?: number;
  }
>;

export type ToolApprovalEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_APPROVAL,
  {
    suspension_id?: string;
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id?: string;
    tool_call_id: string;
    name: string;
    arguments: string;
    reason?: string | null;
    permission?: string;
    effective_permission?: string;
    previous_content?: string | null;
    previous_truncated?: boolean;
    preview_diff?: string;
    preimage_exists?: boolean;
    preimage_sha256?: string | null;
    preview_digest?: string;
  }
>;

export interface TodoItem {
  id: string;
  content: string;
  status: 'pending' | 'in_progress' | 'completed' | 'cancelled';
}

export type ToolResultEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_RESULT,
  {
    tool_call_id: string;
    name: string;
    turn_id?: string;
    content: string;
    is_error: boolean;
    execution_ms?: number | null;
    error_kind?: string;
    runtime_feedback?: string;
    artifacts?: ToolArtifact[];
    stops_turn?: boolean;
    ui_diff?: string;
    citations?: RagCitation[];
    todos?: TodoItem[];
    source_kind?: ToolSource['source_kind'];
    source?: ToolSource;
  }
>;

export type SubagentStartEvent = SessionEventBase<
  typeof EVENT_TYPES.SUBAGENT_START,
  {
    child_session_id?: string;
    subagent_session_id?: string;
    agent?: string;
    agent_role?: string;
    agent_label?: string;
    call_id?: string;
    max_steps?: number;
    batch_seq?: number | null;
    task?: string;
    [key: string]: unknown;
  }
>;

export type SubagentProgressEvent = SessionEventBase<
  typeof EVENT_TYPES.SUBAGENT_PROGRESS,
  { child_session_id: string; call_id: string; steps: number; total_tokens: number }
>;

export interface SubagentSummary {
  findings: string;
  complete: boolean;
  references?: { path: string; start_line?: number | null; end_line?: number | null }[];
}

export type SubagentEndEvent = SessionEventBase<
  typeof EVENT_TYPES.SUBAGENT_END,
  {
    child_session_id?: string;
    subagent_session_id?: string;
    agent?: string;
    agent_label?: string;
    call_id?: string;
    steps?: number;
    timed_out?: boolean;
    status?: string;
    stop_reason?: string;
    is_error?: boolean;
    truncated?: boolean;
    usage?: {
      prompt_tokens?: number;
      completion_tokens?: number;
      cached_tokens?: number;
      total_tokens?: number;
      cost_usd?: number;
    };
    summary?: SubagentSummary | string;
    [key: string]: unknown;
  }
>;

export type ContextInjectedEvent = SessionEventBase<
  typeof EVENT_TYPES.CONTEXT_INJECTED,
  {
    source: string;
    key: string;
    content?: string;
    content_hash?: string;
    scope?: string | null;
    version?: string | number;
    project_skill_revision?: string;
    revoked?: boolean;
    turn_id?: string;
    mode_epoch_id?: string | null;
    plan_phase?: PlanPhase;
  }
>;

export type CompactionSummaryEvent = SessionEventBase<
  typeof EVENT_TYPES.COMPACTION_SUMMARY,
  {
    covers_to_seq?: number;
    covered_to_seq?: number;
    pruned_calls?: Record<string, string> | string[];
    summary: string;
    tier?: 'l1' | 'l2';
    todos?: TodoItem[] | null;
    active_skills?: string[];
  }
>;

export type ModeChangedEvent = SessionEventBase<
  typeof EVENT_TYPES.MODE_CHANGED,
  {
    from_mode: string;
    to_mode: string;
    trigger?: 'user' | 'agent' | string;
    reason?: string;
    mode_epoch_id?: string | null;
    goal_contract?: Record<string, unknown> | null;
  }
>;

export type PlanApprovedEvent = SessionEventBase<
  typeof EVENT_TYPES.PLAN_APPROVED,
  {
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id?: string;
    batch_seq?: number;
    call_index?: number;
    step?: number;
    call_digest?: string;
    plan_phase?: 'plan_approved';
    plan?: { title: string; steps: string[]; risks?: string[] };
  }
>;

export type InteractionQuestionEvent = SessionEventBase<
  typeof EVENT_TYPES.INTERACTION_QUESTION,
  {
    suspension_id: string;
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id: string;
    batch_seq?: number;
    call_index?: number;
    step?: number;
    questions: InteractionQuestion[];
  }
>;

export type InteractionResolvedEvent = SessionEventBase<
  typeof EVENT_TYPES.INTERACTION_RESOLVED,
  {
    suspension_id: string;
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id: string;
    kind: 'approval' | 'question';
    resolution: 'approved' | 'denied' | 'answered' | 'skipped' | 'cancelled' | 'superseded' | string;
    request_seq: number;
    payload?: Record<string, unknown>;
  }
>;

export type InteractionConsumedEvent = SessionEventBase<
  typeof EVENT_TYPES.INTERACTION_CONSUMED,
  {
    suspension_id?: string;
    request_seq: number;
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id?: string;
  }
>;

export interface GoalEvidenceReference {
  observation: string;
  tool_call_id: string;
  tool_name?: string;
  event_seq: number;
}

export type GoalCompletionEvent = SessionEventBase<
  typeof EVENT_TYPES.GOAL_COMPLETION,
  {
    turn_id?: string;
    mode_epoch_id?: string | null;
    call_id?: string;
    summary: string;
    evidence: (GoalEvidenceReference | string)[];
    report_status: 'pending' | 'reported' | 'fallback' | 'truncated' | 'incomplete';
  }
>;

export type AgentInterruptEvent = SessionEventBase<
  typeof EVENT_TYPES.AGENT_INTERRUPT,
  {
    where?: string;
    message?: string;
  }
>;

export type AgentErrorEvent = SessionEventBase<
  typeof EVENT_TYPES.AGENT_ERROR,
  {
    stage?: string;
    message: string;
    status_code?: number | null;
  }
>;

export type SessionEvent =
  | SessionStartEvent
  | SessionForkedEvent
  | ConfigSnapshotEvent
  | TurnStartEvent
  | TurnEndEvent
  | TurnRolledBackEvent
  | StepStartEvent
  | StepEndEvent
  | UserMessageEvent
  | AssistantChunkEvent
  | AssistantMessageEvent
  | LlmUsageEvent
  | ToolCallEvent
  | ToolApprovalEvent
  | ToolResultEvent
  | SubagentStartEvent
  | SubagentProgressEvent
  | SubagentEndEvent
  | ContextInjectedEvent
  | CompactionSummaryEvent
  | ModeChangedEvent
  | PlanApprovedEvent
  | InteractionQuestionEvent
  | InteractionResolvedEvent
  | InteractionConsumedEvent
  | GoalCompletionEvent
  | AgentInterruptEvent
  | AgentErrorEvent;

export const EVENT_CATEGORY_MAP: Record<EventType, EventFilterCategory> = {
  'session/start': 'session_config',
  'session/forked': 'session_config',
  'config/snapshot': 'session_config',
  'turn/start': 'turn_step',
  'turn/end': 'turn_step',
  'turn/rolled_back': 'turn_step',
  'step/start': 'turn_step',
  'step/end': 'turn_step',
  'user/message': 'model',
  'assistant/chunk': 'model',
  'assistant/message': 'model',
  'llm/usage': 'model',
  'tool/call': 'tool_subagent',
  'tool/approval': 'tool_subagent',
  'tool/result': 'tool_subagent',
  'subagent/start': 'tool_subagent',
  'subagent/progress': 'tool_subagent',
  'subagent/end': 'tool_subagent',
  'context/injected': 'context_control',
  'compaction/summary': 'context_control',
  'mode/changed': 'context_control',
  'plan/approved': 'context_control',
  'interaction/question': 'tool_subagent',
  'interaction/resolved': 'tool_subagent',
  'interaction/consumed': 'tool_subagent',
  'goal/completion': 'context_control',
  'agent/interrupt': 'context_control',
  'agent/error': 'context_control',
};

/** Events that directly affect derive_messages() LLM context projection. */
export const MODEL_PROJECTION_EVENT_TYPES: ReadonlySet<EventType> = new Set<EventType>([
  EVENT_TYPES.CONFIG_SNAPSHOT,
  EVENT_TYPES.COMPACTION_SUMMARY,
  EVENT_TYPES.TURN_ROLLED_BACK,
  EVENT_TYPES.USER_MESSAGE,
  EVENT_TYPES.CONTEXT_INJECTED,
  EVENT_TYPES.ASSISTANT_MESSAGE,
  EVENT_TYPES.TOOL_RESULT,
]);
