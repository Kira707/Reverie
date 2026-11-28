/**
 * Strict discriminated union for all 21 canonical Reverie SessionEvent types.
 * Strictly aligned with backend/reverie_runtime/events.py, loop/runner.py,
 * loop/modes.py, tools/builtin/rag_search.py, and tools/builtin/subagent.py.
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
  SUBAGENT_END: 'subagent/end',
  // 5. Context evolution
  CONTEXT_INJECTED: 'context/injected',
  COMPACTION_SUMMARY: 'compaction/summary',
  // 6. Control & error
  MODE_CHANGED: 'mode/changed',
  AGENT_INTERRUPT: 'agent/interrupt',
  AGENT_ERROR: 'agent/error',
} as const;

export type EventType = (typeof EVENT_TYPES)[keyof typeof EVENT_TYPES];

export type EventFilterCategory =
  | 'session_config'
  | 'turn_step'
  | 'model'
  | 'tool_subagent'
  | 'context_control';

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
  max_steps: number;
  cost_usd: number;
  max_cost_usd: number;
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
  }
>;

export type TurnStartEvent = SessionEventBase<
  typeof EVENT_TYPES.TURN_START,
  {
    turn_id: string;
    mode: string;
  }
>;

export type TurnEndEvent = SessionEventBase<
  typeof EVENT_TYPES.TURN_END,
  {
    turn_id: string;
    stop_reason: string;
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
    goal_progress?: GoalProgressSnapshot;
  }
>;

export type UserMessageEvent = SessionEventBase<
  typeof EVENT_TYPES.USER_MESSAGE,
  {
    content: string;
    attachments?: UserAttachment[];
    is_synthetic?: boolean;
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
  }
>;

export type LlmUsageEvent = SessionEventBase<
  typeof EVENT_TYPES.LLM_USAGE,
  {
    model: string;
    prompt_tokens: number;
    completion_tokens: number;
    cached_tokens: number;
    total_tokens: number;
    cost_usd: number;
  }
>;

export type ToolCallEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_CALL,
  {
    tool_call_id: string;
    name: string;
    arguments: string;
  }
>;

export type ToolApprovalEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_APPROVAL,
  {
    tool_call_id: string;
    name: string;
    arguments: string;
    reason?: string | null;
    permission?: string;
  }
>;

export type ToolResultEvent = SessionEventBase<
  typeof EVENT_TYPES.TOOL_RESULT,
  {
    tool_call_id: string;
    name: string;
    content: string;
    is_error: boolean;
    artifacts?: ToolArtifact[];
    stops_turn?: boolean;
    ui_diff?: string;
    citations?: RagCitation[];
  }
>;

export type SubagentStartEvent = SessionEventBase<
  typeof EVENT_TYPES.SUBAGENT_START,
  {
    child_session_id?: string;
    subagent_session_id?: string;
    agent?: string;
    agent_role?: string;
    task?: string;
    [key: string]: unknown;
  }
>;

export type SubagentEndEvent = SessionEventBase<
  typeof EVENT_TYPES.SUBAGENT_END,
  {
    child_session_id?: string;
    subagent_session_id?: string;
    agent?: string;
    steps?: number;
    timed_out?: boolean;
    usage?: {
      prompt_tokens?: number;
      completion_tokens?: number;
      cached_tokens?: number;
      total_tokens?: number;
      cost_usd?: number;
    };
    summary?: string;
    [key: string]: unknown;
  }
>;

export type ContextInjectedEvent = SessionEventBase<
  typeof EVENT_TYPES.CONTEXT_INJECTED,
  {
    source: string;
    key: string;
    content: string;
  }
>;

export type CompactionSummaryEvent = SessionEventBase<
  typeof EVENT_TYPES.COMPACTION_SUMMARY,
  {
    covers_to_seq?: number;
    covered_to_seq?: number;
    pruned_calls?: Record<string, string> | string[];
    summary: string;
  }
>;

export type ModeChangedEvent = SessionEventBase<
  typeof EVENT_TYPES.MODE_CHANGED,
  {
    from_mode: string;
    to_mode: string;
    trigger?: 'user' | 'agent' | string;
    reason?: string;
    goal_contract?: Record<string, unknown> | null;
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
  | SubagentEndEvent
  | ContextInjectedEvent
  | CompactionSummaryEvent
  | ModeChangedEvent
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
  'subagent/end': 'tool_subagent',
  'context/injected': 'context_control',
  'compaction/summary': 'context_control',
  'mode/changed': 'context_control',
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
