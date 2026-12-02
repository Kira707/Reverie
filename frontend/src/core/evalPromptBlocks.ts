/**
 * Pure client-side isomorphic Prompt Block projector for offline Eval trajectories.
 * Mirrors backend/reverie_runtime/session/projection.py so PromptBlocksTab works identically
 * during offline single-task trajectory replay without an active database session.
 */

import type { PromptBlockOut, StructuredPromptViewOut } from '@/types/api';
import { EVENT_TYPES, type SessionEvent } from '@/types/events';
import { mergeSortedEvents } from './eventProjector';

function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.max(1, Math.ceil(text.length / 4));
}

export function buildClientPromptView(
  sessionId: string,
  rawEvents: readonly SessionEvent[],
  contextWindow = 128_000,
): StructuredPromptViewOut {
  const ordered = mergeSortedEvents([], rawEvents);

  // Filter rolled-back intervals
  const ranges: Array<[number, number]> = [];
  for (const ev of ordered) {
    if (ev.type === EVENT_TYPES.TURN_ROLLED_BACK) {
      const lo = ev.data.target_user_seq;
      if (typeof lo === 'number' && lo <= ev.seq) {
        ranges.push([lo, ev.seq]);
      }
    }
  }
  const active = ordered.filter(
    (ev) => !ranges.some(([lo, hi]) => ev.seq >= lo && ev.seq <= hi),
  );

  let latestSnapshot: Extract<SessionEvent, { type: 'config/snapshot' }> | null = null;
  let coversToSeq = -1;
  let summaryBlock: PromptBlockOut | null = null;

  for (const ev of active) {
    if (ev.type === EVENT_TYPES.CONFIG_SNAPSHOT) {
      latestSnapshot = ev;
    } else if (ev.type === EVENT_TYPES.COMPACTION_SUMMARY) {
      coversToSeq =
        typeof ev.data.covers_to_seq === 'number'
          ? ev.data.covers_to_seq
          : typeof ev.data.covered_to_seq === 'number'
            ? ev.data.covered_to_seq
            : ev.seq - 1;
      const summaryMsg = `[历史上下文摘要 (覆盖至 seq=${coversToSeq})]\n${ev.data.summary}`;
      summaryBlock = {
        id: `compaction-${ev.seq}`,
        category: 'compaction_summary',
        label: `Compaction Summary (<= seq ${coversToSeq})`,
        role: 'user',
        content: summaryMsg,
        seq_range: [0, coversToSeq],
        estimated_tokens: estimateTokens(summaryMsg),
        cached_prefix: false,
      };
    }
  }

  const blocks: PromptBlockOut[] = [];
  const messages: Array<Record<string, unknown>> = [];

  if (latestSnapshot && latestSnapshot.data.system_prompt) {
    const sys = latestSnapshot.data.system_prompt;
    messages.push({ role: 'system', content: sys });
    blocks.push({
      id: `system-${latestSnapshot.seq}`,
      category: 'system_core',
      label: 'System Core (Static Prefix)',
      role: 'system',
      content: sys,
      seq_range: [latestSnapshot.seq, latestSnapshot.seq],
      estimated_tokens: estimateTokens(sys),
      cached_prefix: true,
    });
    if (latestSnapshot.data.tools_hash) {
      const toolsDesc = `tools_sha256: ${latestSnapshot.data.tools_hash}\nmode: ${latestSnapshot.data.mode}`;
      blocks.push({
        id: `tools-${latestSnapshot.seq}`,
        category: 'tools_schema',
        label: 'Tools Schema Fingerprint',
        role: 'system',
        content: toolsDesc,
        seq_range: [latestSnapshot.seq, latestSnapshot.seq],
        estimated_tokens: 480,
        cached_prefix: true,
      });
    }
  }

  if (summaryBlock) {
    messages.push({ role: 'user', content: summaryBlock.content });
    blocks.push(summaryBlock);
  }

  const toolResults = new Map<string, Extract<SessionEvent, { type: 'tool/result' }>>();
  for (const ev of active) {
    if (ev.type === EVENT_TYPES.TOOL_RESULT && ev.data.tool_call_id) {
      toolResults.set(ev.data.tool_call_id, ev);
    }
  }

  for (const ev of active) {
    if (ev.seq <= coversToSeq) continue;

    if (ev.type === EVENT_TYPES.USER_MESSAGE) {
      const content = ev.data.content ?? '';
      messages.push({ role: 'user', content });
      blocks.push({
        id: `user-${ev.seq}`,
        category: 'conversation_turn',
        label: ev.data.is_synthetic ? 'Synthetic User Feedback' : 'User Message',
        role: 'user',
        content,
        seq_range: [ev.seq, ev.seq],
        estimated_tokens: estimateTokens(content),
        cached_prefix: false,
      });
    } else if (ev.type === EVENT_TYPES.CONTEXT_INJECTED) {
      const text = `[动态注入:${ev.data.source}:${ev.data.key}]\n${ev.data.content}`;
      messages.push({ role: 'user', content: text });
      blocks.push({
        id: `inject-${ev.seq}`,
        category: 'tail_injection',
        label: `Injected (${ev.data.source}: ${ev.data.key})`,
        role: 'user',
        content: text,
        seq_range: [ev.seq, ev.seq],
        estimated_tokens: estimateTokens(text),
        cached_prefix: false,
      });
    } else if (ev.type === EVENT_TYPES.ASSISTANT_MESSAGE) {
      const text = ev.data.content ?? '';
      const calls = ev.data.tool_calls ?? [];
      const blockContent =
        calls.length > 0 ? `${text}\n${JSON.stringify(calls)}`.trim() : text;
      messages.push({ role: 'assistant', content: text });
      blocks.push({
        id: `assistant-${ev.seq}`,
        category: 'conversation_turn',
        label: 'Assistant Message',
        role: 'assistant',
        content: blockContent,
        seq_range: [ev.seq, ev.seq],
        estimated_tokens: estimateTokens(blockContent),
        cached_prefix: false,
      });

      for (const tc of calls) {
        const res = toolResults.get(tc.id);
        const toolName = tc.function?.name ?? tc.name ?? 'tool';
        const toolBody = res ? res.data.content : '[未完成：调用已中断]';
        messages.push({ role: 'tool', tool_call_id: tc.id, content: toolBody });
        blocks.push({
          id: `tool-${tc.id}`,
          category: 'conversation_turn',
          label: `Tool Result (${toolName})`,
          role: 'tool',
          content: toolBody,
          seq_range: [res ? res.seq : ev.seq, res ? res.seq : ev.seq],
          estimated_tokens: estimateTokens(toolBody),
          cached_prefix: false,
        });
      }
    }
  }

  const totalEstimated = blocks.reduce((acc, b) => acc + b.estimated_tokens, 0);
  const cachedPrefix = blocks
    .filter((b) => b.cached_prefix)
    .reduce((acc, b) => acc + b.estimated_tokens, 0);

  return {
    session_id: sessionId,
    messages,
    blocks,
    total_estimated_tokens: totalEstimated,
    cached_prefix_tokens: cachedPrefix,
    context_window: contextWindow,
    schema_status: 'unavailable',
    effective_tools: [],
  };
}
