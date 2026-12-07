/**
 * Pure, zero-React-dependency event projector.
 * Single-pass deterministic projection: SessionEvent[] -> ProjectedSessionState.
 *
 * Guarantees identical projection across live SSE streaming, after_seq reconnect,
 * Fork branches, Rollback tombstones, Plan/Goal autonomous modes, Subagent spawns,
 * RAG citations, and offline Eval trajectory replay.
 */

import type { ExecutionMode, PendingInteractionOut, SessionStatus } from '@/types/api';
import { parseUnifiedDiff } from './parsers';
import {
  EVENT_CATEGORY_MAP,
  EVENT_TYPES,
  MODEL_PROJECTION_EVENT_TYPES,
  type RagCitation,
  type SessionEvent,
  type TodoItem,
  type ToolSource,
} from '@/types/events';
import type {
  AnnotatedEvent,
  AssistantStepBlock,
  CompactionDividerItem,
  CollaborationStatus,
  ContextWaterline,
  GoalCompletionReport,
  InteractionQuestionItem,
  ModelParamOverrides,
  ParameterCleanWarning,
  ParsedPlanProposal,
  ProjectedSessionState,
  ReasoningEffort,
  RenderTurn,
  RolledBackRange,
  StreamItem,
  ToolCallItem,
  ToolPermissionBadge,
  TurnFileChange,
} from '@/types/ui';

export interface ModelProfileHint {
  contextWindow: number;
  maxOutputTokens: number;
  supportsReasoning: boolean;
  tokenLimitKey: 'max_tokens' | 'max_completion_tokens';
  unsupportedParams: readonly string[];
}

const MODEL_PROFILE_HINTS: Array<{ pattern: string; profile: ModelProfileHint }> = [
  {
    pattern: 'deepseek-v4',
    profile: {
      contextWindow: 1_000_000,
      maxOutputTokens: 32_768,
      supportsReasoning: true,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: [],
    },
  },
  {
    pattern: 'deepseek-reasoner',
    profile: {
      contextWindow: 128_000,
      maxOutputTokens: 16_384,
      supportsReasoning: true,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: ['temperature', 'top_p', 'presence_penalty', 'frequency_penalty'],
    },
  },
  {
    pattern: 'deepseek-chat',
    profile: {
      contextWindow: 128_000,
      maxOutputTokens: 8_192,
      supportsReasoning: false,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: ['reasoning_effort'],
    },
  },
  {
    pattern: 'gpt-4o',
    profile: {
      contextWindow: 128_000,
      maxOutputTokens: 16_384,
      supportsReasoning: false,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: ['reasoning_effort'],
    },
  },
  {
    pattern: 'o1',
    profile: {
      contextWindow: 200_000,
      maxOutputTokens: 32_768,
      supportsReasoning: true,
      tokenLimitKey: 'max_completion_tokens',
      unsupportedParams: ['temperature', 'top_p'],
    },
  },
  {
    pattern: 'o3',
    profile: {
      contextWindow: 200_000,
      maxOutputTokens: 32_768,
      supportsReasoning: true,
      tokenLimitKey: 'max_completion_tokens',
      unsupportedParams: ['temperature', 'top_p'],
    },
  },
  {
    pattern: 'ark-code',
    profile: {
      contextWindow: 256_000,
      maxOutputTokens: 16_384,
      supportsReasoning: true,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: [],
    },
  },
  {
    pattern: 'doubao',
    profile: {
      contextWindow: 128_000,
      maxOutputTokens: 16_384,
      supportsReasoning: true,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: [],
    },
  },
  {
    pattern: 'qwen',
    profile: {
      contextWindow: 131_072,
      maxOutputTokens: 8_192,
      supportsReasoning: false,
      tokenLimitKey: 'max_tokens',
      unsupportedParams: ['reasoning_effort'],
    },
  },
];

const DEFAULT_MODEL_PROFILE: ModelProfileHint = {
  contextWindow: 1_000_000,
  maxOutputTokens: 32_768,
  supportsReasoning: true,
  tokenLimitKey: 'max_tokens',
  unsupportedParams: [],
};

export function inferModelProfile(modelId: string | null | undefined): ModelProfileHint {
  const normalized = (modelId ?? '').toLowerCase();
  for (const item of MODEL_PROFILE_HINTS) {
    if (normalized.includes(item.pattern)) {
      return item.profile;
    }
  }
  return DEFAULT_MODEL_PROFILE;
}

/**
 * Mirrors backend ParameterResolver.resolve() so ModelParamsPopover can surface
 * amber warnings when a parameter will be stripped or renamed for the active model.
 */
export function resolveModelParamWarnings(
  modelId: string | null | undefined,
  overrides: ModelParamOverrides,
  reasoningEffort?: ReasoningEffort,
): ParameterCleanWarning[] {
  const profile = inferModelProfile(modelId);
  const warnings: ParameterCleanWarning[] = [];

  if (
    overrides.temperature !== undefined &&
    profile.unsupportedParams.includes('temperature')
  ) {
    warnings.push({
      param: 'temperature',
      action: 'stripped',
      detail: `${modelId || '当前推理模型'} 不支持 temperature，后端 ParameterResolver 将自动剥离`,
    });
  }

  if (
    overrides.max_tokens !== undefined &&
    profile.tokenLimitKey === 'max_completion_tokens'
  ) {
    warnings.push({
      param: 'max_tokens',
      action: 'renamed',
      detail: `${modelId || '当前模型'} 要求使用 max_completion_tokens，后端将自动重命名映射`,
    });
  }

  if (
    reasoningEffort !== undefined &&
    profile.unsupportedParams.includes('reasoning_effort')
  ) {
    warnings.push({
      param: 'reasoning_effort',
      action: 'stripped',
      detail: `${modelId || '当前模型'} 不支持 reasoning_effort，后端将自动忽略`,
    });
  }

  return warnings;
}

export function inferToolPermission(toolName: string): ToolPermissionBadge {
  const lower = toolName.toLowerCase();
  if (lower.startsWith('mcp:') || lower.includes(':')) return 'MCP';
  if (lower === 'subagent' || lower.includes('subagent') || lower.includes('delegate')) {
    return 'SUBAGENT';
  }
  if (
    lower === 'write' ||
    lower === 'edit' ||
    lower === 'todo_write' ||
    lower.includes('write') ||
    lower.includes('edit') ||
    lower.includes('delete')
  ) {
    return 'WRITE';
  }
  if (
    lower === 'run_command' ||
    lower === 'run_python' ||
    lower === 'bash' ||
    lower === 'exec' ||
    lower === 'shell' ||
    lower === 'python' ||
    lower.includes('run_') ||
    lower.includes('exec')
  ) {
    return 'EXEC';
  }
  return 'READ';
}

export function parsePlanProposal(rawArgs: string): ParsedPlanProposal | null {
  try {
    const parsed = JSON.parse(rawArgs) as Record<string, unknown>;
    const title = typeof parsed.title === 'string' ? parsed.title.trim() : '';
    const rawSteps = Array.isArray(parsed.steps) ? parsed.steps : [];
    const steps = rawSteps
      .map((s) => (typeof s === 'string' ? s.trim() : String(s ?? '').trim()))
      .filter(Boolean);
    const rawRisks = Array.isArray(parsed.risks) ? parsed.risks : [];
    const risks = rawRisks
      .map((r) => (typeof r === 'string' ? r.trim() : String(r ?? '').trim()))
      .filter(Boolean);
    if (!title && steps.length === 0) return null;
    return {
      title: title || '执行方案审批',
      steps,
      risks,
    };
  } catch {
    return null;
  }
}

export function summarizeToolArgs(rawArgs: string): string {
  const trimmed = rawArgs.trim();
  if (!trimmed || trimmed === '{}') return '';

  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return trimmed.slice(0, 96);
    }
    if (Array.isArray(parsed.argv) && parsed.argv.length > 0) {
      const cmd = parsed.argv.map((x) => String(x)).join(' ');
      return cmd;
    }
    const preferredKeys = [
      'title',
      'agent_role',
      'pattern',
      'query',
      'path',
      'file_path',
      'glob',
      'command',
      'url',
      'name',
      'task',
    ];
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
    return parts.join('  ');
  } catch {
    return trimmed.slice(0, 96);
  }
}

export function formatCompactTokens(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return '0';
  if (tokens >= 1_000_000) {
    const millions = tokens / 1_000_000;
    return `${millions.toFixed(millions >= 10 || Number.isInteger(millions) ? 0 : 1).replace(/\.0$/, '')}M`;
  }
  if (tokens >= 1_000) {
    const thousands = tokens / 1_000;
    return `${thousands.toFixed(thousands >= 100 || Number.isInteger(thousands) ? 0 : 1).replace(/\.0$/, '')}K`;
  }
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

const CHILD_SESSION_REGEX = /child_session_id=([0-9a-fA-F-]{8,64})/;

function projectFileChange(item: ToolCallItem): TurnFileChange | null {
  const diff = item.uiDiff ? parseUnifiedDiff(item.uiDiff) : null;
  const newHeader = diff?.lines.find((line) => line.kind === 'header' && line.text.startsWith('+++ b/'));
  const result = item.resultContent ?? '';
  const writeResult = /^(Created|Updated) (.+) \((\d+) lines, \d+ bytes\)\.$/.exec(result);
  const resultPath = writeResult?.[2] ?? /^Edited (.+): replaced \d+ occurrence\(s\)\.$/.exec(result)?.[1];
  let path = newHeader?.text.slice('+++ b/'.length) ?? resultPath;
  if (!path) {
    try {
      const args = JSON.parse(item.argumentsRaw);
      if (typeof args?.path === 'string') path = args.path;
    } catch {
      return null;
    }
  }
  if (!path) return null;

  const normalized = path.trim().replace(/\\/g, '/');
  const parts = normalized.split('/').filter((part) => part && part !== '.');
  if (!parts.length || normalized.startsWith('/') || /[:\0]/.test(normalized) || parts.includes('..')) return null;
  const created = item.name === 'write' && (
    result.startsWith('Created ') ||
    diff?.lines.some((line) => line.kind === 'header' && line.text === '--- /dev/null')
  );
  return {
    path: parts.join('/'),
    status: created ? 'created' : 'modified',
    added: diff?.added ?? (created ? Number(writeResult?.[3] ?? 0) : 0),
    removed: diff?.removed ?? 0,
  };
}

function legacyToolSource(name: string): ToolSource | undefined {
  if (name === 'web_search' || name === 'web_fetch') return { source_kind: name };
  if (name === 'kb_search') return { source_kind: 'document' };
  if (name.startsWith('mcp_')) return { source_kind: 'mcp' };
  return undefined;
}

export interface ProjectOptions {
  contextWindow?: number;
  defaultModel?: string;
  sessionStatus?: string;
  pendingInteraction?: PendingInteractionOut | null;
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

  // Pass 2: fold active events into RenderTurn[], CompactionDivider[], citations, and Goal/Plan state.
  const streamItems: StreamItem[] = [];
  let hasTodoResult = false;
  const todoCheckpoint: { turn: RenderTurn | null; coversToSeq: number } = { turn: null, coversToSeq: -1 };
  const startedTurns = new Set<RenderTurn>();
  const turnsById = new Map<string, RenderTurn>();
  const toolTurns = new Map<string, RenderTurn>();
  const turns: RenderTurn[] = [];
  const toolIndex = new Map<string, ToolCallItem>();
  const toolBySuspensionId = new Map<string, ToolCallItem>();
  const questionBySuspensionId = new Map<string, InteractionQuestionItem>();
  const citationsByChunkId: Record<string, RagCitation> = {};
  let lastActiveSubagentCall: ToolCallItem | null = null;

  let currentTurn: RenderTurn | null = null;
  let currentStep: AssistantStepBlock | null = null;
  let currentMode = 'standard';
  let currentModeEpoch: string | null = null;
  let stepCounter = 0;

  let reasoningStartMs: number | null = null;
  let reasoningEndMs: number | null = null;

  let latestPromptTokens = 0;
  let latestCachedTokens = 0;
  let latestCompletionTokens = 0;
  let latestTotalTokens = 0;
  let cumulativeTokens = 0;
  let cumulativeCostUsd = 0;
  let activeModel = options.defaultModel ?? '';
  let hasUsage = false;
  let isWaterlineEstimated = false;

  let turnActive = false;
  let sawErrorInTurn = false;
  let lastTurnStoppedReason: string | null = null;
  let lastTurnOutcome: string | null = null;
  const unresolvedApprovals = new Set<string>();
  const unresolvedQuestions = new Set<string>();
  let latestGoalCompletion: GoalCompletionReport | null = null;

  const stopCurrentStepStreaming = (): void => {
    if (currentStep) {
      currentStep.reasoningStreaming = false;
      currentStep.contentStreaming = false;
    }
  };

  const closePendingTools = (turn: RenderTurn, endedAtMs: number, message: string): void => {
    for (const step of turn.steps) {
      for (const item of step.toolCalls) {
        if (item.status !== 'running' && item.status !== 'awaiting_approval') continue;
        unresolvedApprovals.delete(item.id);
        item.status = 'error';
        item.isError = true;
        item.endedAtMs = endedAtMs;
        item.resultContent = message;
      }
    }
  };

  const ensureTurn = (): RenderTurn => {
    if (!currentTurn) {
      const syntheticTurn: RenderTurn = {
        id: `turn-orphan-${turns.length}`,
        userSeq: -1,
        userContent: '',
        userAttachments: [],
        userTimeMs: firstTimeMs,
        isSynthetic: true,
        mode: currentMode,
        steps: [],
        fileChanges: [],
        injections: [],
        modeChanges: [],
        errors: [],
        interrupts: [],
        questionItems: [],
        todos: [],
        planPhase: currentMode === 'plan' ? 'plan_drafting' : null,
        goalProgress: null,
        goalCompleted: false,
        goalCompletion: null,
        isRunning: turnActive,
        stopReason: null,
        outcome: null,
        finishReason: null,
        truncated: false,
        lastAssistantSeq: null,
      };
      turns.push(syntheticTurn);
      streamItems.push({ kind: 'turn', turn: syntheticTurn });
      currentTurn = syntheticTurn;
    }
    return currentTurn;
  };

  const findTurn = (turnId?: string): RenderTurn | null => {
    if (!turnId) return currentTurn;
    return turnsById.get(turnId) ?? (currentTurn?.turnId ? null : currentTurn);
  };

  const ensureStep = (): AssistantStepBlock => {
    const turn = ensureTurn();
    if (!currentStep) {
      const nextIdx = turn.steps.length;
      currentStep = {
        id: `${turn.id}-step-${nextIdx}`,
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
      turn.steps.push(currentStep);
      reasoningStartMs = null;
      reasoningEndMs = null;
    }
    return currentStep;
  };

  const childSession = activeEvents.some((event) => event.type === EVENT_TYPES.SESSION_START && Boolean(event.data.parent_id));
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
        // A Goal stop-guard continuation carries the turn ID of the original user message.
        if (ev.data.is_synthetic && ev.data.turn_id && turnsById.has(ev.data.turn_id)) break;
        if (currentTurn) {
          currentTurn.isRunning = false;
        }
        const turn: RenderTurn = {
          id: `turn-${ev.seq}`,
          turnId: ev.data.turn_id,
          userSeq: ev.seq,
          userContent: String(ev.data.content ?? ''),
          userAttachments: Array.isArray(ev.data.attachments) ? ev.data.attachments : [],
          userTimeMs: ev.time_ms,
          isSynthetic: Boolean(ev.data.is_synthetic),
          mode: currentMode,
          steps: [],
          fileChanges: [],
          injections: [],
          modeChanges: [],
          errors: [],
          interrupts: [],
          questionItems: [],
          todos: [],
          planPhase: currentMode === 'plan' ? 'plan_drafting' : null,
          goalProgress: null,
          goalCompleted: false,
          goalCompletion: null,
          isRunning: true,
          stopReason: null,
          outcome: null,
          finishReason: null,
          truncated: false,
          lastAssistantSeq: null,
        };
        turns.push(turn);
        streamItems.push({ kind: 'turn', turn });
        currentTurn = turn;
        if (turn.turnId) turnsById.set(turn.turnId, turn);
        currentStep = null;
        turnActive = true;
        sawErrorInTurn = false;
        lastTurnStoppedReason = null;
        lastTurnOutcome = null;
        break;
      }

      case EVENT_TYPES.TURN_START: {
        if (ev.data.mode) currentMode = ev.data.mode;
        currentModeEpoch = ev.data.mode_epoch_id ?? null;
        turnActive = true;
        sawErrorInTurn = false;
        lastTurnStoppedReason = null;
        lastTurnOutcome = null;
        const match = findTurn(ev.data.turn_id);
        if (match !== currentTurn) {
          if (currentTurn) currentTurn.isRunning = false;
          currentTurn = match;
          currentStep = null;
        }
        const turn = ensureTurn();
        turn.mode = currentMode;
        turn.turnId = ev.data.turn_id;
        turn.planPhase = currentMode === 'plan' ? (ev.data.plan_phase ?? 'plan_drafting') : null;
        turn.isRunning = true;
        turnsById.set(ev.data.turn_id, turn);
        startedTurns.add(turn);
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
        step.assistantUsedTools = Boolean(ev.data.tool_calls?.length);
        step.finishReason = ev.data.finish_reason ?? null;
        if (currentTurn) {
          currentTurn.lastAssistantSeq = ev.seq;
        }
        break;
      }

      case EVENT_TYPES.LLM_USAGE: {
        if (ev.data.failed && ev.data.usage_available === false) {
          break;
        }
        const pt = Number(ev.data.prompt_tokens) || 0;
        const ct = Number(ev.data.completion_tokens) || 0;
        const ca = Number(ev.data.cached_tokens) || 0;
        const tt = Number(ev.data.total_tokens) || pt + ct;
        const cost = Number(ev.data.cost_usd) || 0;
        cumulativeTokens += tt;
        cumulativeCostUsd += cost;
        // Only main-loop step usage reflects the active conversation context waterline.
        const isMainStepUsage = !ev.data.purpose || ev.data.purpose === 'step' || (childSession && ev.data.purpose === 'subagent');
        if (isMainStepUsage) {
          latestPromptTokens = pt;
          latestCachedTokens = Math.min(ca, pt);
          latestCompletionTokens = ct;
          latestTotalTokens = tt;
          if (ev.data.model) activeModel = ev.data.model;
          hasUsage = true;
          isWaterlineEstimated = false;
        }
        break;
      }

      case EVENT_TYPES.TOOL_CALL: {
        if (ev.data.name === 'memory_propose') break;
        const step = ensureStep();
        const callId = ev.data.tool_call_id;
        const toolName = ev.data.name || 'tool';
        const argsRaw = ev.data.arguments ?? '{}';
        const waveSize = ev.data.subagent_wave_size ?? ev.data.read_wave_size;
        const item: ToolCallItem = {
          id: callId,
          callSeq: ev.seq,
          name: toolName,
          argumentsRaw: argsRaw,
          summary: summarizeToolArgs(argsRaw),
          permissionBadge: inferToolPermission(toolName),
          status: 'running',
          readWave: waveSize && ev.data.batch_seq !== undefined
            ? { key: `${ev.data.batch_seq}:${ev.data.read_wave_start}`, size: waveSize,
                ...(ev.data.subagent_wave_size ? { delegated: true } : {}) }
            : undefined,
          startedAtMs: ev.time_ms,
          endedAtMs: null,
          durationMs: null,
          resultContent: null,
          isError: false,
          artifacts: [],
          uiDiff: null,
          citations: [],
          suspensionId: null,
          approvalReason: null,
          approvalPermission: null,
          resolutionStatus: null,
          childSessionId: null,
          subagentAgent: null,
          subagentSteps: null,
          subagentTokens: null,
          subagentStatus: null,
          subagentTruncated: false,
          planProposal: toolName === 'submit_plan' ? parsePlanProposal(argsRaw) : null,
        };
        step.toolCalls.push(item);
        toolIndex.set(callId, item);
        toolTurns.set(callId, ensureTurn());
        if (toolName === 'subagent') {
          lastActiveSubagentCall = item;
        }
        break;
      }

      case EVENT_TYPES.TOOL_APPROVAL: {
        const callId = ev.data.tool_call_id;
        const suspensionId = ev.data.suspension_id ?? null;
        const effectivePerm = ev.data.effective_permission ?? ev.data.permission ?? null;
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
            summary: summarizeToolArgs(argsRaw),
            permissionBadge: inferToolPermission(toolName),
            status: 'awaiting_approval',
            startedAtMs: ev.time_ms,
            endedAtMs: null,
            durationMs: null,
            resultContent: null,
            isError: false,
            artifacts: [],
            uiDiff: null,
            citations: [],
            suspensionId,
            approvalReason: ev.data.reason ?? null,
            approvalPermission: effectivePerm,
            resolutionStatus: null,
            childSessionId: null,
            subagentAgent: null,
            subagentSteps: null,
            subagentTokens: null,
            subagentStatus: null,
            subagentTruncated: false,
            planProposal: toolName === 'submit_plan' ? parsePlanProposal(argsRaw) : null,
          };
          step.toolCalls.push(item);
          toolIndex.set(callId, item);
          toolTurns.set(callId, ensureTurn());
        } else {
          item.status = 'awaiting_approval';
          item.suspensionId = suspensionId ?? item.suspensionId;
          item.approvalReason = ev.data.reason ?? null;
          item.approvalPermission = effectivePerm;
          item.resolutionStatus = null;
          if (item.name === 'submit_plan' && !item.planProposal) {
            item.planProposal = parsePlanProposal(item.argumentsRaw);
          }
        }
        item.approvalRequestedAtMs = ev.time_ms;
        item.previousContent = ev.data.previous_content;
        item.previousTruncated = ev.data.previous_truncated;
        item.previewDiff = ev.data.preview_diff;
        if (suspensionId) {
          toolBySuspensionId.set(suspensionId, item);
        }
        unresolvedApprovals.add(callId);
        turnActive = false;
        if (currentTurn) {
          currentTurn.isRunning = false;
        }
        break;
      }

      case EVENT_TYPES.PLAN_APPROVED: {
        const callId = ev.data.call_id;
        const turn = (callId ? toolTurns.get(callId) : null) ?? findTurn(ev.data.turn_id);
        if (turn && (turn !== currentTurn || !currentModeEpoch || currentModeEpoch === ev.data.mode_epoch_id)) {
          turn.planPhase = ev.data.plan_phase ?? 'plan_approved';
        }
        if (callId) {
          unresolvedApprovals.delete(callId);
          const item = toolIndex.get(callId);
          if (item) {
            item.resolutionStatus = 'approved';
          }
        }
        break;
      }

      case EVENT_TYPES.INTERACTION_QUESTION: {
        const turn = ensureTurn();
        const suspensionId = ev.data.suspension_id;
        const qItem: InteractionQuestionItem = {
          suspensionId,
          callId: ev.data.call_id ?? '',
          seq: ev.seq,
          questions: Array.isArray(ev.data.questions) ? ev.data.questions : [],
          status: 'pending',
        };
        turn.questionItems.push(qItem);
        questionBySuspensionId.set(suspensionId, qItem);
        unresolvedQuestions.add(suspensionId);
        turnActive = false;
        turn.isRunning = false;
        stopCurrentStepStreaming();
        break;
      }

      case EVENT_TYPES.INTERACTION_RESOLVED: {
        const suspensionId = ev.data.suspension_id;
        const callId = ev.data.call_id;
        const resolution = ev.data.resolution;

        const qItem = suspensionId ? questionBySuspensionId.get(suspensionId) : undefined;
        if (qItem) {
          unresolvedQuestions.delete(suspensionId);
          qItem.resolutionPayload = ev.data.payload;
          qItem.status =
            resolution === 'answered'
              ? 'answered'
              : resolution === 'skipped'
                ? 'skipped'
                : resolution === 'superseded'
                  ? 'superseded'
                  : 'cancelled';
        }

        const toolItem =
          (suspensionId ? toolBySuspensionId.get(suspensionId) : undefined) ??
          (callId ? toolIndex.get(callId) : undefined);
        if (toolItem) {
          unresolvedApprovals.delete(toolItem.id);
          if (
            resolution === 'approved' ||
            resolution === 'denied' ||
            resolution === 'cancelled' ||
            resolution === 'superseded'
          ) {
            toolItem.resolutionStatus = resolution;
          }
          if (toolItem.approvalRequestedAtMs !== undefined) {
            toolItem.approvalWaitMs = Math.max(0, ev.time_ms - toolItem.approvalRequestedAtMs);
          }
          if (toolItem.status === 'awaiting_approval') {
            if (resolution === 'approved') toolItem.status = 'running';
            if (resolution === 'denied' || resolution === 'cancelled' || resolution === 'superseded') {
              toolItem.status = 'error';
            }
          }
        }
        break;
      }

      case EVENT_TYPES.INTERACTION_CONSUMED: {
        const turn = findTurn(ev.data.turn_id);
        if (turn && turn === currentTurn && !turn.stopReason) {
          turnActive = true;
          turn.isRunning = true;
        }
        break;
      }

      case EVENT_TYPES.GOAL_COMPLETION: {
        const report: GoalCompletionReport = {
          seq: ev.seq,
          summary: ev.data.summary ?? '',
          evidence: Array.isArray(ev.data.evidence) ? ev.data.evidence : [],
          reportStatus: ev.data.report_status ?? 'reported',
        };
        latestGoalCompletion = report;
        const turn = findTurn(ev.data.turn_id) ?? (!currentTurn ? ensureTurn() : null);
        if (turn) {
          turn.goalCompleted = true;
          turn.goalCompletion = report;
        }
        break;
      }

      case EVENT_TYPES.SUBAGENT_START: {
        const childId = ev.data.child_session_id ?? ev.data.subagent_session_id ?? null;
        const target = ev.data.call_id ? toolIndex.get(ev.data.call_id) : lastActiveSubagentCall;
        if (target && childId) {
          target.childSessionId = childId;
          target.subagentAgent = ev.data.agent_label ?? ev.data.agent ?? ev.data.agent_role ?? null;
          target.subagentRole = ev.data.agent;
          target.subagentMaxSteps = ev.data.max_steps;
          target.subagentSteps = 0;
          target.subagentTokens = 0;
        }
        break;
      }

      case EVENT_TYPES.SUBAGENT_PROGRESS: {
        const target = toolIndex.get(ev.data.call_id);
        if (target?.childSessionId === ev.data.child_session_id) {
          target.subagentSteps = ev.data.steps;
          target.subagentTokens = ev.data.total_tokens;
        }
        break;
      }

      case EVENT_TYPES.SUBAGENT_END: {
        const childId = ev.data.child_session_id ?? ev.data.subagent_session_id ?? null;
        const agent = ev.data.agent_label ?? ev.data.agent ?? null;
        const steps = typeof ev.data.steps === 'number' ? ev.data.steps : null;
        const tokens =
          typeof ev.data.usage?.total_tokens === 'number' ? ev.data.usage.total_tokens : null;
        const target = ev.data.call_id ? toolIndex.get(ev.data.call_id) : (
          (childId
            ? Array.from(toolIndex.values()).find((t) => t.childSessionId === childId)
            : null) ?? lastActiveSubagentCall);
        if (target) {
          if (childId) target.childSessionId = childId;
          if (agent) target.subagentAgent = agent;
          if (steps !== null) target.subagentSteps = steps;
          if (tokens !== null) target.subagentTokens = tokens;
          target.subagentStatus =
            ev.data.status ??
            (ev.data.timed_out ? 'timed_out' : ev.data.is_error ? 'error' : 'completed');
          target.subagentTruncated = Boolean(ev.data.truncated);
          if (typeof ev.data.summary === 'object') target.subagentSummary = ev.data.summary;
        }
        break;
      }

      case EVENT_TYPES.TOOL_RESULT: {
        if (ev.data.name === 'memory_propose') break;
        const callId = ev.data.tool_call_id;
        const owner = toolTurns.get(callId) ?? findTurn(ev.data.turn_id) ?? ensureTurn();
        if (ev.data.name === 'todo_write' && !ev.data.is_error) {
          const legacy = ev.data.content?.startsWith('Updated todo list:\n');
          const snapshot = ev.data.todos ?? (legacy ? [...ev.data.content.matchAll(
            /^\[( |~|x)\] \(([^\n]*?)\) ([^\n]*)$/gm,
          )].map((match): TodoItem => ({
            id: match[2] ?? '', content: match[3] ?? '',
            status: match[1] === 'x' ? 'completed' : match[1] === '~' ? 'in_progress' : 'pending',
          })) : null);
          if (snapshot) {
            owner.todos = snapshot;
            hasTodoResult = true;
          }
        }
        unresolvedApprovals.delete(callId);
        const citations = Array.isArray(ev.data.citations) ? ev.data.citations : [];
        for (const c of citations) {
          if (c && typeof c.chunk_id === 'string' && c.chunk_id) {
            citationsByChunkId[c.chunk_id] = c;
          }
        }

        if (!currentModeEpoch && ev.data.name === 'submit_plan' && !ev.data.is_error) {
          owner.planPhase = 'plan_approved';
        }
        if (ev.data.name === 'complete_goal' && !ev.data.is_error) {
          owner.goalCompleted = true;
        }

        let item = toolIndex.get(callId);
        const resultContent = ev.data.content ?? '';
        const source = ev.data.source ?? legacyToolSource(ev.data.name);
        const regexChildMatch =
          ev.data.name === 'subagent' ? CHILD_SESSION_REGEX.exec(resultContent) : null;
        const fallbackChildId = regexChildMatch?.[1] ?? null;

        if (!item) {
          const step = ensureStep();
          item = {
            id: callId,
            callSeq: ev.seq,
            name: ev.data.name || 'tool',
            argumentsRaw: '{}',
            summary: '',
            permissionBadge: inferToolPermission(ev.data.name || 'tool'),
            status: ev.data.is_error ? 'error' : 'success',
            startedAtMs: ev.time_ms,
            endedAtMs: ev.time_ms,
            durationMs: ev.data.execution_ms ?? null,
            resultContent,
            isError: Boolean(ev.data.is_error),
            artifacts: Array.isArray(ev.data.artifacts) ? ev.data.artifacts : [],
            uiDiff: ev.data.ui_diff ?? null,
            citations,
            source,
            suspensionId: null,
            approvalReason: null,
            approvalPermission: null,
            resolutionStatus: null,
            childSessionId: fallbackChildId,
            subagentAgent: null,
            subagentSteps: null,
            subagentTokens: null,
            subagentStatus: null,
            subagentTruncated: false,
            planProposal: null,
          };
          step.toolCalls.push(item);
          toolIndex.set(callId, item);
          toolTurns.set(callId, owner);
        } else {
          item.status = ev.data.is_error ? 'error' : 'success';
          item.endedAtMs = ev.time_ms;
          item.durationMs = ev.data.execution_ms !== undefined ? ev.data.execution_ms : (
            item.resolutionStatus === 'denied' || item.resolutionStatus === 'cancelled' ||
            item.resolutionStatus === 'superseded' || ev.data.error_kind === 'not_executed'
              ? null
              : item.approvalRequestedAtMs === undefined
                ? Math.max(0, ev.time_ms - item.startedAtMs)
                : item.approvalWaitMs === undefined
                  ? null
                  : Math.max(0, ev.time_ms - item.approvalRequestedAtMs - item.approvalWaitMs)
          );
          item.resultContent = resultContent;
          item.isError = Boolean(ev.data.is_error);
          item.artifacts = Array.isArray(ev.data.artifacts) ? ev.data.artifacts : [];
          item.uiDiff = ev.data.ui_diff ?? null;
          item.citations = citations;
          item.source = source;
          if (!item.childSessionId && fallbackChildId) {
            item.childSessionId = fallbackChildId;
          }
        }
        if (!ev.data.is_error && (ev.data.name === 'write' || ev.data.name === 'edit')) {
          const change = projectFileChange(item);
          if (change) {
            const changes = owner.fileChanges;
            const existing = changes.find((entry) => entry.path === change.path);
            if (existing) {
              existing.added += change.added;
              existing.removed += change.removed;
              if (change.status === 'created') existing.status = 'created';
            } else {
              changes.push(change);
            }
          }
        }
        break;
      }

      case EVENT_TYPES.STEP_END: {
        const turn: RenderTurn | null = findTurn(ev.data.turn_id) ?? (!currentTurn ? ensureTurn() : null);
        if (turn === currentTurn) stopCurrentStepStreaming();
        if (turn && ev.data.goal_progress) {
          turn.goalProgress = ev.data.goal_progress;
          turn.goalCompleted ||= ev.data.goal_progress.completed;
        }
        break;
      }

      case EVENT_TYPES.CONTEXT_INJECTED: {
        if (ev.data.source === 'memory' || ev.data.source === 'workspace_instruction') break;
        if (ev.data.source === 'mode' && ev.data.plan_phase &&
            (!currentModeEpoch || currentModeEpoch === ev.data.mode_epoch_id)) {
          const turn = findTurn(ev.data.turn_id);
          if (turn === currentTurn) currentMode = 'plan';
          if (turn) turn.planPhase = ev.data.plan_phase;
        }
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

      case EVENT_TYPES.MODE_CHANGED: {
        const nextMode = String(ev.data.to_mode || currentMode);
        const prevMode = String(ev.data.from_mode || currentMode);
        currentMode = nextMode;
        currentModeEpoch = ev.data.mode_epoch_id ?? null;
        if (currentTurn && !currentTurn.stopReason) {
          currentTurn.mode = nextMode;
          if (nextMode === 'plan') currentTurn.planPhase = 'plan_drafting';
          currentTurn.modeChanges.push({
            seq: ev.seq,
            fromMode: prevMode,
            toMode: nextMode,
            trigger: ev.data.trigger ?? 'agent',
            reason: ev.data.reason ?? '',
            timeMs: ev.time_ms,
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
        if (Array.isArray(ev.data.todos) && !hasTodoResult && (activeEvents[0]?.seq ?? 0) > 0) {
          // Only a truncated history needs a checkpoint fallback. A session-wide
          // checkpoint must not copy an observed checklist into a later turn.
          const owner = todoCheckpoint.turn ?? [...turns].reverse().find((turn) => turn.userSeq <= coversToSeq) ??
            (!currentTurn ? ensureTurn() : null);
          if (owner && coversToSeq >= Math.max(todoCheckpoint.coversToSeq, owner.userSeq)) {
            owner.todos = ev.data.todos;
            todoCheckpoint.turn = owner;
            todoCheckpoint.coversToSeq = coversToSeq;
          }
        }
        const divider: CompactionDividerItem = {
          id: `compaction-${ev.seq}`,
          seq: ev.seq,
          coversToSeq,
          prunedCount,
          summary,
          tier: ev.data.tier,
          timeMs: ev.time_ms,
        };
        streamItems.push({ kind: 'compaction', compaction: divider });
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
          closePendingTools(currentTurn, ev.time_ms, '工具执行已中断。');
          currentTurn.interrupts.push({
            seq: ev.seq,
            where: ev.data.where ?? 'runtime',
            message: ev.data.message === 'user_requested'
              ? '已手动停止生成'
              : ev.data.message ?? '已中断生成',
          });
        }
        break;
      }

      case EVENT_TYPES.AGENT_ERROR: {
        sawErrorInTurn = true;
        stopCurrentStepStreaming();
        if (currentTurn) {
          closePendingTools(currentTurn, ev.time_ms, '代理运行出错，工具未返回结果。');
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
        const turn: RenderTurn | null = findTurn(ev.data.turn_id) ?? (!currentTurn ? ensureTurn() : null);
        const stopReason = ev.data.stop_reason ?? 'stop';
        const outcome = ev.data.outcome ?? null;
        if (turn === currentTurn) {
          turnActive = false;
          lastTurnStoppedReason = stopReason;
          lastTurnOutcome = outcome;
          if (stopReason === 'error') sawErrorInTurn = true;
          stopCurrentStepStreaming();
        }
        if (turn) {
          if (ev.data.goal_progress) {
            turn.goalProgress = ev.data.goal_progress;
            turn.goalCompleted ||= ev.data.goal_progress.completed;
          }
          turn.isRunning = false;
          turn.stopReason = stopReason;
          turn.outcome = outcome;
          turn.finishReason = ev.data.finish_reason ?? null;
          turn.truncated = Boolean(ev.data.truncated);
          const interrupted = outcome === 'interrupted' ||
            stopReason === 'interrupted' || stopReason.endsWith('_timeout');
          closePendingTools(turn, ev.time_ms,
            interrupted ? '工具执行已中断。' : '本轮已结束，工具未返回结果。');
        }
        break;
      }

      default:
        break;
    }
  }

  // Reconcile trailing turn running state against authoritative backend session status.
  if (
    options.sessionStatus === 'idle' &&
    unresolvedApprovals.size === 0 &&
    unresolvedQuestions.size === 0
  ) {
    turnActive = false;
    stopCurrentStepStreaming();
    if (currentTurn && currentTurn.isRunning) {
      currentTurn.isRunning = false;
      if (!currentTurn.stopReason) {
        currentTurn.stopReason = 'stop';
      }
    }
  }

  let derivedStatus: SessionStatus = 'idle';
  const pendingApprovalCallId =
    unresolvedApprovals.size > 0 ? (Array.from(unresolvedApprovals)[0] ?? null) : null;
  const pendingApprovalItem =
    pendingApprovalCallId !== null ? (toolIndex.get(pendingApprovalCallId) ?? null) : null;
  const pendingApprovalSuspensionId =
    pendingApprovalItem?.suspensionId ??
    (options.pendingInteraction &&
    options.pendingInteraction.kind === 'approval' &&
    (!pendingApprovalItem || options.pendingInteraction.call_id === pendingApprovalItem.id)
      ? options.pendingInteraction.suspension_id
      : null);
  const isPlanPendingApproval = pendingApprovalItem?.name === 'submit_plan';

  const pendingQuestionId =
    unresolvedQuestions.size > 0 ? (Array.from(unresolvedQuestions)[0] ?? null) : null;
  const pendingQuestionItem =
    pendingQuestionId !== null ? (questionBySuspensionId.get(pendingQuestionId) ?? null) : null;

  if (pendingQuestionItem !== null) {
    derivedStatus = 'awaiting_input';
  } else if (pendingApprovalCallId !== null) {
    derivedStatus = 'awaiting_approval';
  } else if (turnActive) {
    derivedStatus = 'running';
  } else if (sawErrorInTurn || lastTurnStoppedReason === 'error') {
    derivedStatus = 'error';
  }

  const latestTurn: RenderTurn | undefined = turns.at(-1);
  const planPhase = latestTurn?.planPhase ?? null;
  const activeTaskTurn = latestTurn && (startedTurns.has(latestTurn) || latestTurn.goalProgress || latestTurn.planPhase === 'plan_approved') &&
    !latestTurn.stopReason && options.sessionStatus !== 'error' &&
    !latestTurn.goalCompleted && !latestTurn.goalProgress?.tripped_breaker &&
    latestTurn.interrupts.length === 0 && latestTurn.errors.length === 0 &&
    (latestTurn.isRunning || derivedStatus === 'awaiting_input' || derivedStatus === 'awaiting_approval') &&
    (latestTurn.mode === 'plan' || latestTurn.mode === 'goal')
    ? latestTurn : null;

  let collaborationStatus: CollaborationStatus | null = null;
  if (derivedStatus === 'awaiting_input' || options.sessionStatus === 'awaiting_input') {
    collaborationStatus = 'awaiting_input';
  } else if (derivedStatus === 'awaiting_approval' || options.sessionStatus === 'awaiting_approval') {
    collaborationStatus = isPlanPendingApproval || options.pendingInteraction?.name === 'submit_plan'
      ? 'awaiting_plan'
      : 'awaiting_tool';
  } else if (lastTurnOutcome === 'blocked') {
    collaborationStatus = 'blocked';
  } else if (turnActive && planPhase === 'plan_approved') {
    collaborationStatus = 'executing_plan';
  } else if (turnActive && planPhase === 'plan_drafting') {
    collaborationStatus = 'drafting_plan';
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

  const activeMode: ExecutionMode =
    currentMode === 'plan' || currentMode === 'goal' ? currentMode : 'standard';

  return {
    streamItems,
    activeTaskTurn,
    turns,
    annotatedEvents,
    rolledBackRanges,
    waterline,
    derivedStatus,
    activeMode,
    latestSeq,
    canRollback,
    pendingApprovalCallId,
    pendingApprovalSuspensionId,
    pendingApprovalItem,
    pendingQuestionItem,
    isPlanPendingApproval,
    planApproved: planPhase === 'plan_approved',
    planPhase,
    collaborationStatus,
    goalCompleted: latestTurn?.goalCompleted ?? false,
    latestGoalCompletion,
    citationsByChunkId,
    activeModel,
    stepCount: stepCounter,
  };
}
