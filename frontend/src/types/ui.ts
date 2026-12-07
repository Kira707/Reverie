/**
 * UI projection & dynamic workspace panel types.
 */

import type { ExecutionMode, SessionStatus, ThemePreference, ThinkingEffort } from './api';
import type {
  EventFilterCategory,
  GoalEvidenceReference,
  GoalProgressSnapshot,
  InteractionQuestion,
  PlanPhase,
  RagCitation,
  SessionEvent,
  SubagentSummary,
  TodoItem,
  ToolArtifact,
  ToolSource,
  UserAttachment,
} from './events';

export type ThemeMode = 'dark' | 'light';
export type { ThemePreference, ThinkingEffort };
export type InspectorTab = 'prompt' | 'events' | 'files' | 'skills';
export type ReasoningEffort = 'low' | 'medium' | 'high';
export type EdgeAuraState = 'none' | 'awaiting_approval' | 'error' | 'goal_completed';
export type SettingsSection = 'general' | 'agent' | 'memory' | 'providers' | 'account';

export type RightPaneTabKind = 'file' | 'workspace' | 'extensions' | 'trace' | 'launcher';

export interface RightPaneTab {
  id: string;
  kind: RightPaneTabKind;
  title: string;
  /** File path when kind === 'file' */
  filePath?: string;
  /** Optional line span highlight when jumping from citation */
  startLine?: number;
  endLine?: number;
  /** Optional turn index when kind === 'trace' */
  turnIndex?: number;
}

export type ToolPermissionBadge = 'READ' | 'WRITE' | 'EXEC' | 'MCP' | 'SUBAGENT';

export interface PreviewAnchor {
  path: string;
  startLine?: number;
  endLine?: number;
  page?: number;
  token: number;
}

export interface ParsedPlanProposal {
  title: string;
  steps: string[];
  risks: string[];
}

export interface ModelParamOverrides {
  temperature?: number;
  max_tokens?: number;
}

export interface ParameterCleanWarning {
  param: string;
  action: 'stripped' | 'renamed';
  detail: string;
}

export interface ToolCallItem {
  id: string;
  callSeq: number;
  suspensionId: string | null;
  name: string;
  argumentsRaw: string;
  summary: string;
  permissionBadge: ToolPermissionBadge;
  status: 'running' | 'awaiting_approval' | 'success' | 'error';
  startedAtMs: number;
  endedAtMs: number | null;
  durationMs: number | null;
  resultContent: string | null;
  isError: boolean;
  artifacts: ToolArtifact[];
  uiDiff: string | null;
  citations: RagCitation[];
  source?: ToolSource;
  approvalReason: string | null;
  approvalRequestedAtMs?: number;
  approvalWaitMs?: number;
  previousContent?: string | null;
  previousTruncated?: boolean;
  previewDiff?: string;
  readWave?: { key: string; size: number; delegated?: boolean };
  approvalPermission: string | null;
  resolutionStatus: string | null;
  childSessionId: string | null;
  subagentAgent: string | null;
  subagentRole?: string;
  subagentMaxSteps?: number;
  subagentSummary?: SubagentSummary;
  subagentSteps: number | null;
  subagentTokens: number | null;
  subagentStatus: string | null;
  subagentTruncated: boolean;
  planProposal: ParsedPlanProposal | null;
}

export interface InteractionQuestionItem {
  suspensionId: string;
  callId: string;
  seq: number;
  questions: InteractionQuestion[];
  status: 'pending' | 'answered' | 'skipped' | 'cancelled' | 'superseded';
  resolutionPayload?: Record<string, unknown>;
}

export interface GoalCompletionReport {
  seq: number;
  summary: string;
  evidence: (GoalEvidenceReference | string)[];
  reportStatus: 'pending' | 'reported' | 'fallback' | 'truncated' | 'incomplete';
}

export interface AssistantStepBlock {
  id: string;
  stepIndex: number;
  reasoning: string;
  reasoningStreaming: boolean;
  reasoningDurationMs: number | null;
  content: string;
  contentStreaming: boolean;
  assistantMessageSeq: number | null;
  assistantUsedTools?: boolean;
  finishReason: string | null;
  toolCalls: ToolCallItem[];
}

export interface ContextInjectionNotice {
  seq: number;
  source: string;
  key: string;
  content: string;
  revoked?: boolean;
}

export interface ModeChangeNotice {
  seq: number;
  fromMode: string;
  toMode: string;
  trigger: 'user' | 'agent' | string;
  reason: string;
  timeMs: number;
}

export interface TurnErrorNotice {
  seq: number;
  stage: string;
  message: string;
  statusCode: number | null;
}

export interface TurnInterruptNotice {
  seq: number;
  where: string;
  message: string;
}

export interface TurnFileChange {
  path: string;
  status: 'created' | 'modified';
  added: number;
  removed: number;
}

export interface RenderTurn {
  id: string;
  turnId?: string;
  userSeq: number;
  userContent: string;
  userAttachments: UserAttachment[];
  userTimeMs: number;
  isSynthetic: boolean;
  mode: string;
  steps: AssistantStepBlock[];
  fileChanges: TurnFileChange[];
  injections: ContextInjectionNotice[];
  modeChanges: ModeChangeNotice[];
  questionItems: InteractionQuestionItem[];
  todos: TodoItem[];
  planPhase: PlanPhase | null;
  goalProgress: GoalProgressSnapshot | null;
  goalCompleted: boolean;
  goalCompletion: GoalCompletionReport | null;
  errors: TurnErrorNotice[];
  interrupts: TurnInterruptNotice[];
  isRunning: boolean;
  stopReason: string | null;
  outcome: string | null;
  finishReason: string | null;
  truncated: boolean;
  lastAssistantSeq: number | null;
}

export interface CompactionDividerItem {
  id: string;
  seq: number;
  coversToSeq: number;
  prunedCount: number;
  summary: string;
  timeMs: number;
  tier?: 'l1' | 'l2';
}

export type StreamItem =
  | { kind: 'turn'; turn: RenderTurn }
  | { kind: 'compaction'; compaction: CompactionDividerItem };

export interface ContextWaterline {
  promptTokens: number;
  cachedTokens: number;
  completionTokens: number;
  latestTotalTokens: number;
  cumulativeTokens: number;
  cumulativeCostUsd: number;
  contextWindow: number;
  usageRatio: number;
  cachedRatio: number;
  cacheHitRate: number;
  model: string;
  isEstimated: boolean;
  hasUsage: boolean;
}

export interface RolledBackRange {
  targetUserSeq: number;
  rollbackSeq: number;
}

export interface AnnotatedEvent {
  event: SessionEvent;
  category: EventFilterCategory;
  isModelProjected: boolean;
  isRolledBack: boolean;
  rolledBackBySeq: number | null;
  relativeTimeMs: number;
}

export interface ProjectedSessionState {
  streamItems: StreamItem[];
  activeTaskTurn: RenderTurn | null;
  turns: RenderTurn[];
  annotatedEvents: AnnotatedEvent[];
  rolledBackRanges: RolledBackRange[];
  waterline: ContextWaterline;
  derivedStatus: SessionStatus;
  activeMode: ExecutionMode;
  latestSeq: number;
  canRollback: boolean;
  pendingApprovalCallId: string | null;
  pendingApprovalSuspensionId: string | null;
  pendingApprovalItem: ToolCallItem | null;
  pendingQuestionItem: InteractionQuestionItem | null;
  isPlanPendingApproval: boolean;
  planApproved: boolean;
  planPhase: PlanPhase | null;
  collaborationStatus: CollaborationStatus | null;
  goalCompleted: boolean;
  latestGoalCompletion: GoalCompletionReport | null;
  citationsByChunkId: Record<string, RagCitation>;
  activeModel: string;
  stepCount: number;
}

export type CollaborationStatus =
  | 'awaiting_input'
  | 'awaiting_plan'
  | 'awaiting_tool'
  | 'drafting_plan'
  | 'executing_plan'
  | 'blocked';
