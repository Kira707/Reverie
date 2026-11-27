/**
 * Pure, zero-React-dependency event projector.
 * Single-pass deterministic projection: SessionEvent[] -> ProjectedSessionState.
 *
 * Guarantees identical projection across live SSE streaming, after_seq reconnect,
 * Fork branches, Rollback tombstones, and offline Eval trajectory replay.
 */

import type { SessionStatus } from '@/types/api';
import {
  EVENT_CATEGORY_MAP,
  EVENT_TYPES,
  MODEL_PROJECTION_EVENT_TYPES,
  type SessionEvent,
} from '@/types/events';
import type {
  AnnotatedEvent,
  AssistantStepBlock,
  CompactionDividerItem,
  ContextWaterline,
  ProjectedSessionState,
  RenderTurn,
  RolledBackRange,
  StreamItem,
  ToolCallItem,
  ToolPermissionBadge,
} from '@/types/ui';

export interface ModelProfileHint {
  contextWindow: number;
  supportsReasoning: boolean;
}

const MODEL_PROFILE_HINTS: Array<{ pattern: string; profile: ModelProfileHint }> = [
  { pattern: 'deepseek-reasoner', profile: { contextWindow: 128_000, supportsReasoning: true } },
  { pattern: 'deepseek-chat', profile: { contextWindow: 128_000, supportsReasoning: false } },
  { pattern: 'gpt-4o', profile: { contextWindow: 128_000, supportsReasoning: false } },
  { pattern: 'o1', profile: { contextWindow: 200_000, supportsReasoning: true } },
  { pattern: 'o3', profile: { contextWindow: 200_000, supportsReasoning: true } },
  { pattern: 'ark-code', profile: { contextWindow: 256_000, supportsReasoning: true } },
  { pattern: 'doubao', profile: { contextWindow: 128_000, supportsReasoning: true } },
  { pattern: 'qwen', profile: { contextWindow: 131_072, supportsReasoning: false } },
];

export function inferModelProfile(modelId: string | null | undefined): ModelProfileHint {
  const normalized = (modelId ?? '').toLowerCase();
  for (const item of MODEL_PROFILE_HINTS) {
    if (normalized.includes(item.pattern)) {
      return item.profile;
    }
  }
  return { contextWindow: 128_000, supportsReasoning: false };
}

export function inferToolPermission(toolName: string): ToolPermissionBadge {
  const lower = toolName.toLowerCase();
  if (lower.startsWith('mcp:') || lower.includes(':')) return 'MCP';
  if (lower.includes('subagent') || lower.includes('delegate')) return 'SUBAGENT';
  if (
    lower === 'write' ||
    lower === 'edit' ||
    lower.includes('write') ||
    lower.includes('edit') ||
    lower.includes('delete')
  ) {
    return 'WRITE';
  }
  if (
    lower === 'bash' ||
    lower === 'exec' ||
    lower === 'shell' ||
    lower === 'python' ||
    lower.includes('run') ||
    lower.includes('exec')
  ) {
    return 'EXEC';
  }
  return 'READ';
}

export function summarizeToolArgs(toolName: string, rawArgs: string): string {
  const trimmed = rawArgs.trim();
  if (!trimmed || trimmed === '{}') return toolName;

  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return `${toolName}  ${trimmed.slice(0, 96)}`;
    }
    const preferredKeys = ['pattern', 'query', 'path', 'file_path', 'glob', 'command', 'url'];
    const parts: string[] = [];
    for (const key of preferredKeys) {
      const val = parsed[key];
      if (typeof val === 'string' && val.length > 0) {
        parts.push(val.length > 56 ? `${val.slice(0, 56)}…` : val);
      }
    }
    if (parts.length === 0) {
      for (const [k, v] of Object.entries(parsed).slice(0, 2)) {
        const rendered = typeof v === 'string' ? v : JSON.stringify(v);
        parts.push(`${k}=${rendered.slice(0, 40)}`);
      }
    }
    return `${toolName}  ${parts.join('  ')}`;
  } catch {
    return `${toolName}  ${trimmed.slice(0, 96)}`;
  }
}

export function formatCompactTokens(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return '0';
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(2)}M`;
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}K`;
  return String(Math.round(tokens));
}

export function formatCostUsd(cost: number): string {
  if (!Number.isFinite(cost) || cost <= 0) return '$0.0000';
  if (cost >= 1) return `$${cost.toFixed(2)}`;
  if (cost >= 0.01) return `$${cost.toFixed(4)}`;
  return `$${cost.toFixed(5)}`;
}

export function formatDurationMs(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function mergeSortedEvents(
  existing: readonly SessionEvent[],
  incoming: readonly SessionEvent[],
): SessionEvent[] {
  if (incoming.length === 0) return existing.slice();
  const bySeq = new Map<number, SessionEvent>();
  for (const ev of existing) {
    bySeq.set(ev.seq, ev);
  }
  for (const ev of incoming) {
    bySeq.set(ev.seq, ev);
  }
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

export interface ProjectOptions {
  contextWindow?: number;
  defaultModel?: string;
}

export function projectSessionUiState(
  rawEvents: readonly SessionEvent[],
  options: ProjectOptions = {},
): ProjectedSessionState {
  // Ensure deterministic order & deduplicate by seq.
  const ordered = mergeSortedEvents([], rawEvents);
  const firstTimeMs = ordered[0]?.time_ms ?? 0;

  // Pass 1: collect rollback tombstones [target_user_seq, rollback.seq].
  const rolledBackRanges: RolledBackRange[] = [];
  for (const ev of ordered) {
    if (ev.type === EVENT_TYPES.TURN_ROLLED_BACK) {
      const targetSeq = ev.data.target_user_seq;
      if (typeof targetSeq === 'number' && targetSeq <= ev.seq) {
        rolledBackRanges.push({ targetUserSeq: targetSeq, rollbackSeq: ev.seq });
      }
    }
  }

  const findRollbackSeq = (seq: number): number | null => {
    for (const range of rolledBackRanges) {
      if (seq >= range.targetUserSeq && seq <= range.rollbackSeq) {
        return range.rollbackSeq;
      }
    }
    return null;
  };

  const annotatedEvents: AnnotatedEvent[] = [];
  const activeEvents: SessionEvent[] = [];

  for (const ev of ordered) {
    const rbSeq = findRollbackSeq(ev.seq);
    const isRolledBack = rbSeq !== null;
    annotatedEvents.push({
      event: ev,
      category: EVENT_CATEGORY_MAP[ev.type] ?? 'context_control',
      isModelProjected: MODEL_PROJECTION_EVENT_TYPES.has(ev.type),
      isRolledBack,
      rolledBackBySeq: rbSeq,
      relativeTimeMs: Math.max(0, ev.time_ms - firstTimeMs),
    });
    if (!isRolledBack) {
      activeEvents.push(ev);
    }
  }

  // Pass 2: fold active events into RenderTurn[], CompactionDivider[], and waterline metrics.
  const streamItems: StreamItem[] = [];
  const turns: RenderTurn[] = [];
  const toolIndex = new Map<string, ToolCallItem>();

  let currentTurn: RenderTurn | null = null;
  let currentStep: AssistantStepBlock | null = null;
  let currentMode = 'standard';
  let stepCounter = 0;

  // Reasoning timing tracking for the active streaming step
  let reasoningStartMs: number | null = null;
  let reasoningEndMs: number | null = null;

  // Waterline / Usage tracking
  let latestPromptTokens = 0;
  let latestCachedTokens = 0;
  let latestCompletionTokens = 0;
  let latestTotalTokens = 0;
  let cumulativeTokens = 0;
  let cumulativeCostUsd = 0;
  let activeModel = options.defaultModel ?? '';
  let hasUsage = false;
  let isWaterlineEstimated = false;

  // Status tracking
  let turnActive = false;
  let sawErrorInTurn = false;
  let lastTurnStoppedReason: string | null = null;
  const unresolvedApprovals = new Set<string>();

  const stopCurrentStepStreaming = (): void => {
    if (currentStep) {
      currentStep.reasoningStreaming = false;
      currentStep.contentStreaming = false;
    }
  };

  const ensureStep = (): AssistantStepBlock => {
    if (!currentTurn) {
      const syntheticTurn: RenderTurn = {
        id: `turn-orphan-${stepCounter}`,
        userSeq: -1,
        userContent: '',
        userAttachments: [],
        userTimeMs: firstTimeMs,
        isSynthetic: true,
        mode: currentMode,
        steps: [],
        injections: [],
        errors: [],
        interrupts: [],
        isRunning: turnActive,
        stopReason: null,
        lastAssistantSeq: null,
      };
      turns.push(syntheticTurn);
      streamItems.push({ kind: 'turn', turn: syntheticTurn });
      currentTurn = syntheticTurn;
    }
    if (!currentStep) {
      const nextIdx = currentTurn.steps.length;
      currentStep = {
        id: `${currentTurn.id}-step-${nextIdx}`,
        stepIndex: nextIdx,
        reasoning: '',
        reasoningStreaming: false,
        reasoningDurationMs: null,
        content: '',
        contentStreaming: false,
        assistantMessageSeq: null,
        finishReason: null,
        toolCalls: [],
      };
      currentTurn.steps.push(currentStep);
      reasoningStartMs = null;
      reasoningEndMs = null;
    }
    return currentStep;
  };

  for (const ev of activeEvents) {
    switch (ev.type) {
      case EVENT_TYPES.SESSION_START: {
        if (ev.data.mode) currentMode = ev.data.mode;
        break;
      }

      case EVENT_TYPES.SESSION_FORKED: {
        // Fork snapshots copy history up to assistant/message (before turn/end),
        // so the forked boundary cleanly terminates any copied turn as idle.
        turnActive = false;
        stopCurrentStepStreaming();
        if (currentTurn) {
          currentTurn.isRunning = false;
          if (!currentTurn.stopReason) {
            currentTurn.stopReason = 'forked';
          }
        }
        break;
      }

      case EVENT_TYPES.CONFIG_SNAPSHOT: {
        if (ev.data.mode) currentMode = ev.data.mode;
        break;
      }

      case EVENT_TYPES.USER_MESSAGE: {
        if (currentTurn) {
          currentTurn.isRunning = false;
        }
        const turn: RenderTurn = {
          id: `turn-${ev.seq}`,
          userSeq: ev.seq,
          userContent: String(ev.data.content ?? ''),
          userAttachments: Array.isArray(ev.data.attachments) ? ev.data.attachments : [],
          userTimeMs: ev.time_ms,
          isSynthetic: Boolean(ev.data.is_synthetic),
          mode: currentMode,
          steps: [],
          injections: [],
          errors: [],
          interrupts: [],
          isRunning: true,
          stopReason: null,
          lastAssistantSeq: null,
        };
        turns.push(turn);
        streamItems.push({ kind: 'turn', turn });
        currentTurn = turn;
        currentStep = null;
        turnActive = true;
        sawErrorInTurn = false;
        lastTurnStoppedReason = null;
        break;
      }

      case EVENT_TYPES.TURN_START: {
        if (ev.data.mode) currentMode = ev.data.mode;
        turnActive = true;
        sawErrorInTurn = false;
        lastTurnStoppedReason = null;
        if (currentTurn) {
          currentTurn.mode = currentMode;
          currentTurn.isRunning = true;
        }
        break;
      }

      case EVENT_TYPES.STEP_START: {
        stepCounter += 1;
        currentStep = null;
        const step = ensureStep();
        step.stepIndex = typeof ev.data.step === 'number' ? ev.data.step : step.stepIndex;
        break;
      }

      case EVENT_TYPES.ASSISTANT_CHUNK: {
        const step = ensureStep();
        const rDelta = ev.data.reasoning_delta ?? '';
        const cDelta = ev.data.delta ?? '';
        if (rDelta) {
          if (reasoningStartMs === null) reasoningStartMs = ev.time_ms;
          reasoningEndMs = ev.time_ms;
          step.reasoning += rDelta;
          step.reasoningStreaming = true;
          step.reasoningDurationMs = Math.max(0, reasoningEndMs - reasoningStartMs);
        }
        if (cDelta) {
          if (step.reasoningStreaming) {
            step.reasoningStreaming = false;
            if (reasoningStartMs !== null) {
              step.reasoningDurationMs = Math.max(0, ev.time_ms - reasoningStartMs);
            }
          }
          step.content += cDelta;
          step.contentStreaming = true;
        }
        break;
      }

      case EVENT_TYPES.ASSISTANT_MESSAGE: {
        const step = ensureStep();
        const authoritativeContent = ev.data.content ?? '';
        const authoritativeReasoning = ev.data.reasoning ?? '';
        step.content = authoritativeContent;
        if (authoritativeReasoning) {
          step.reasoning = authoritativeReasoning;
        }
        if (reasoningStartMs !== null && step.reasoningDurationMs === null) {
          step.reasoningDurationMs = Math.max(0, ev.time_ms - reasoningStartMs);
        }
        step.reasoningStreaming = false;
        step.contentStreaming = false;
        step.assistantMessageSeq = ev.seq;
        step.finishReason = ev.data.finish_reason ?? null;
        if (currentTurn) {
          currentTurn.lastAssistantSeq = ev.seq;
        }
        break;
      }

      case EVENT_TYPES.LLM_USAGE: {
        const pt = Number(ev.data.prompt_tokens) || 0;
        const ct = Number(ev.data.completion_tokens) || 0;
        const ca = Number(ev.data.cached_tokens) || 0;
        const tt = Number(ev.data.total_tokens) || pt + ct;
        const cost = Number(ev.data.cost_usd) || 0;
        latestPromptTokens = pt;
        latestCachedTokens = Math.min(ca, pt);
        latestCompletionTokens = ct;
        latestTotalTokens = tt;
        cumulativeTokens += tt;
        cumulativeCostUsd += cost;
        if (ev.data.model) activeModel = ev.data.model;
        hasUsage = true;
        isWaterlineEstimated = false;
        break;
      }

      case EVENT_TYPES.TOOL_CALL: {
        const step = ensureStep();
        const callId = ev.data.tool_call_id;
        const toolName = ev.data.name || 'tool';
        const argsRaw = ev.data.arguments ?? '{}';
        const item: ToolCallItem = {
          id: callId,
          callSeq: ev.seq,
          name: toolName,
          argumentsRaw: argsRaw,
          summary: summarizeToolArgs(toolName, argsRaw),
          permissionBadge: inferToolPermission(toolName),
          status: 'running',
          startedAtMs: ev.time_ms,
          endedAtMs: null,
          durationMs: null,
          resultContent: null,
          isError: false,
          artifacts: [],
          uiDiff: null,
          approvalReason: null,
          approvalPermission: null,
        };
        step.toolCalls.push(item);
        toolIndex.set(callId, item);
        break;
      }

      case EVENT_TYPES.TOOL_APPROVAL: {
        const callId = ev.data.tool_call_id;
        let item = toolIndex.get(callId);
        if (!item) {
          const step = ensureStep();
          const toolName = ev.data.name || 'tool';
          const argsRaw = ev.data.arguments ?? '{}';
          item = {
            id: callId,
            callSeq: ev.seq,
            name: toolName,
            argumentsRaw: argsRaw,
            summary: summarizeToolArgs(toolName, argsRaw),
            permissionBadge: inferToolPermission(toolName),
            status: 'awaiting_approval',
            startedAtMs: ev.time_ms,
            endedAtMs: null,
            durationMs: null,
            resultContent: null,
            isError: false,
            artifacts: [],
            uiDiff: null,
            approvalReason: ev.data.reason ?? null,
            approvalPermission: ev.data.permission ?? null,
          };
          step.toolCalls.push(item);
          toolIndex.set(callId, item);
        } else {
          item.status = 'awaiting_approval';
          item.approvalReason = ev.data.reason ?? null;
          item.approvalPermission = ev.data.permission ?? null;
        }
        unresolvedApprovals.add(callId);
        turnActive = false;
        if (currentTurn) {
          currentTurn.isRunning = false;
        }
        break;
      }

      case EVENT_TYPES.TOOL_RESULT: {
        const callId = ev.data.tool_call_id;
        unresolvedApprovals.delete(callId);
        let item = toolIndex.get(callId);
        if (!item) {
          const step = ensureStep();
          item = {
            id: callId,
            callSeq: ev.seq,
            name: ev.data.name || 'tool',
            argumentsRaw: '{}',
            summary: ev.data.name || 'tool',
            permissionBadge: inferToolPermission(ev.data.name || 'tool'),
            status: ev.data.is_error ? 'error' : 'success',
            startedAtMs: ev.time_ms,
            endedAtMs: ev.time_ms,
            durationMs: 0,
            resultContent: ev.data.content ?? '',
            isError: Boolean(ev.data.is_error),
            artifacts: Array.isArray(ev.data.artifacts) ? ev.data.artifacts : [],
            uiDiff: ev.data.ui_diff ?? null,
            approvalReason: null,
            approvalPermission: null,
          };
          step.toolCalls.push(item);
          toolIndex.set(callId, item);
        } else {
          item.status = ev.data.is_error ? 'error' : 'success';
          item.endedAtMs = ev.time_ms;
          item.durationMs = Math.max(0, ev.time_ms - item.startedAtMs);
          item.resultContent = ev.data.content ?? '';
          item.isError = Boolean(ev.data.is_error);
          item.artifacts = Array.isArray(ev.data.artifacts) ? ev.data.artifacts : [];
          item.uiDiff = ev.data.ui_diff ?? null;
        }
        break;
      }

      case EVENT_TYPES.STEP_END: {
        stopCurrentStepStreaming();
        break;
      }

      case EVENT_TYPES.CONTEXT_INJECTED: {
        if (currentTurn) {
          currentTurn.injections.push({
            seq: ev.seq,
            source: ev.data.source || 'context',
            key: ev.data.key || '',
            content: ev.data.content || '',
          });
        }
        break;
      }

      case EVENT_TYPES.COMPACTION_SUMMARY: {
        const coversToSeq =
          typeof ev.data.covers_to_seq === 'number'
            ? ev.data.covers_to_seq
            : typeof ev.data.covered_to_seq === 'number'
              ? ev.data.covered_to_seq
              : ev.seq - 1;
        const rawPruned = ev.data.pruned_calls;
        const prunedCount = Array.isArray(rawPruned)
          ? rawPruned.length
          : rawPruned && typeof rawPruned === 'object'
            ? Object.keys(rawPruned).length
            : 0;
        const summary = ev.data.summary ?? '';
        const divider: CompactionDividerItem = {
          id: `compaction-${ev.seq}`,
          seq: ev.seq,
          coversToSeq,
          prunedCount,
          summary,
          timeMs: ev.time_ms,
        };
        streamItems.push({ kind: 'compaction', compaction: divider });
        // Estimate compacted waterline until the next llm/usage arrives.
        const estimatedSummaryTokens = Math.max(256, Math.ceil(summary.length / 4) + 512);
        latestPromptTokens =
          latestPromptTokens > 0
            ? Math.min(latestPromptTokens, estimatedSummaryTokens)
            : estimatedSummaryTokens;
        latestCachedTokens = Math.min(latestCachedTokens, latestPromptTokens);
        isWaterlineEstimated = true;
        break;
      }

      case EVENT_TYPES.AGENT_INTERRUPT: {
        stopCurrentStepStreaming();
        if (currentTurn) {
          currentTurn.interrupts.push({
            seq: ev.seq,
            where: ev.data.where ?? 'runtime',
            message: ev.data.message ?? '已协作式中断执行',
          });
        }
        break;
      }

      case EVENT_TYPES.AGENT_ERROR: {
        sawErrorInTurn = true;
        stopCurrentStepStreaming();
        if (currentTurn) {
          currentTurn.errors.push({
            seq: ev.seq,
            stage: ev.data.stage ?? 'runtime',
            message: ev.data.message ?? 'Unknown runtime error',
            statusCode: ev.data.status_code ?? null,
          });
        }
        break;
      }

      case EVENT_TYPES.TURN_END: {
        turnActive = false;
        lastTurnStoppedReason = ev.data.stop_reason ?? 'stop';
        if (lastTurnStoppedReason === 'error') {
          sawErrorInTurn = true;
        }
        stopCurrentStepStreaming();
        if (currentTurn) {
          currentTurn.isRunning = false;
          currentTurn.stopReason = lastTurnStoppedReason;
        }
        break;
      }

      default:
        break;
    }
  }

  // Derive terminal session status strictly from the event log.
  let derivedStatus: SessionStatus = 'idle';
  const pendingApprovalCallId =
    unresolvedApprovals.size > 0 ? Array.from(unresolvedApprovals)[0] ?? null : null;

  if (pendingApprovalCallId !== null) {
    derivedStatus = 'awaiting_approval';
  } else if (turnActive) {
    derivedStatus = 'running';
  } else if (sawErrorInTurn || lastTurnStoppedReason === 'error') {
    derivedStatus = 'error';
  }

  const profileHint = inferModelProfile(activeModel);
  const contextWindow =
    options.contextWindow && options.contextWindow > 0
      ? options.contextWindow
      : profileHint.contextWindow;

  const usageRatio = contextWindow > 0 ? Math.min(1, latestPromptTokens / contextWindow) : 0;
  const cachedRatio = contextWindow > 0 ? Math.min(usageRatio, latestCachedTokens / contextWindow) : 0;
  const cacheHitRate = latestPromptTokens > 0 ? latestCachedTokens / latestPromptTokens : 0;

  const waterline: ContextWaterline = {
    promptTokens: latestPromptTokens,
    cachedTokens: latestCachedTokens,
    completionTokens: latestCompletionTokens,
    latestTotalTokens,
    cumulativeTokens,
    cumulativeCostUsd,
    contextWindow,
    usageRatio,
    cachedRatio,
    cacheHitRate,
    model: activeModel,
    isEstimated: isWaterlineEstimated,
    hasUsage,
  };

  const hasNonSyntheticUserTurn = turns.some((t) => t.userSeq >= 0 && !t.isSynthetic);
  const canRollback = derivedStatus !== 'running' && (hasNonSyntheticUserTurn || turns.length > 0);
  const latestSeq = ordered.length > 0 ? (ordered[ordered.length - 1]?.seq ?? -1) : -1;

  return {
    streamItems,
    turns,
    annotatedEvents,
    rolledBackRanges,
    waterline,
    derivedStatus,
    latestSeq,
    canRollback,
    pendingApprovalCallId,
    activeModel,
    stepCount: stepCounter,
  };
}
