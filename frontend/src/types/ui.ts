/**
 * UI projection types produced by pure core/eventProjector.ts.
 */

import type { SessionStatus } from './api';
import type { EventFilterCategory, SessionEvent, ToolArtifact, UserAttachment } from './events';

export type ThemeMode = 'dark' | 'light';
export type InspectorTab = 'prompt' | 'events' | 'files' | 'skills';
export type ReasoningEffort = 'low' | 'medium' | 'high';

export type ToolPermissionBadge = 'READ' | 'WRITE' | 'EXEC' | 'MCP' | 'SUBAGENT';

export interface ToolCallItem {
  id: string;
  callSeq: number;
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
  approvalReason: string | null;
  approvalPermission: string | null;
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
  finishReason: string | null;
  toolCalls: ToolCallItem[];
}

export interface ContextInjectionNotice {
  seq: number;
  source: string;
  key: string;
  content: string;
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

export interface RenderTurn {
  id: string;
  userSeq: number;
  userContent: string;
  userAttachments: UserAttachment[];
  userTimeMs: number;
  isSynthetic: boolean;
  mode: string;
  steps: AssistantStepBlock[];
  injections: ContextInjectionNotice[];
  errors: TurnErrorNotice[];
  interrupts: TurnInterruptNotice[];
  isRunning: boolean;
  stopReason: string | null;
  lastAssistantSeq: number | null;
}

export interface CompactionDividerItem {
  id: string;
  seq: number;
  coversToSeq: number;
  prunedCount: number;
  summary: string;
  timeMs: number;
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
  turns: RenderTurn[];
  annotatedEvents: AnnotatedEvent[];
  rolledBackRanges: RolledBackRange[];
  waterline: ContextWaterline;
  derivedStatus: SessionStatus;
  latestSeq: number;
  canRollback: boolean;
  pendingApprovalCallId: string | null;
  activeModel: string;
  stepCount: number;
}
