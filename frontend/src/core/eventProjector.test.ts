import { describe, expect, it } from 'vitest';
import type { SessionEvent } from '@/types/events';
import { projectSessionUiState } from './eventProjector';

function ev<T extends SessionEvent['type']>(
  seq: number,
  type: T,
  data: Extract<SessionEvent, { type: T }>['data'],
  timeMs = 1_700_000_000_000 + seq * 100,
): SessionEvent {
  return { seq, type, time_ms: timeMs, data } as SessionEvent;
}

describe('eventProjector (pure deterministic projection)', () => {
  it('merges streaming chunks and authoritatively finalizes on assistant/message', () => {
    const events: SessionEvent[] = [
      ev(0, 'session/start', { mode: 'standard', project_id: 'p1', parent_id: null }),
      ev(1, 'user/message', { content: 'Explain attention', attachments: [], is_synthetic: false }),
      ev(2, 'turn/start', { turn_id: 't1', mode: 'standard' }),
      ev(3, 'step/start', { step: 0 }),
      ev(4, 'assistant/chunk', { delta: '', reasoning_delta: 'Let me ' }, 1000),
      ev(5, 'assistant/chunk', { delta: '', reasoning_delta: 'think.' }, 1400),
      ev(6, 'assistant/chunk', { delta: 'Hello ', reasoning_delta: '' }, 1600),
    ];

    const streaming = projectSessionUiState(events);
    expect(streaming.derivedStatus).toBe('running');
    expect(streaming.turns).toHaveLength(1);
    expect(streaming.turns[0]?.steps[0]?.reasoning).toBe('Let me think.');
    expect(streaming.turns[0]?.steps[0]?.reasoningStreaming).toBe(false);
    expect(streaming.turns[0]?.steps[0]?.reasoningDurationMs).toBe(600);
    expect(streaming.turns[0]?.steps[0]?.content).toBe('Hello ');
    expect(streaming.turns[0]?.steps[0]?.contentStreaming).toBe(true);

    const finalized = projectSessionUiState([
      ...events,
      ev(7, 'assistant/message', {
        content: 'Hello world!',
        reasoning: 'Let me think.',
        tool_calls: [],
        finish_reason: 'stop',
      }),
      ev(8, 'llm/usage', {
        model: 'deepseek-chat',
        prompt_tokens: 10000,
        completion_tokens: 500,
        cached_tokens: 7500,
        total_tokens: 10500,
        cost_usd: 0.0042,
      }),
      ev(9, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
    ]);

    expect(finalized.derivedStatus).toBe('idle');
    expect(finalized.turns[0]?.steps[0]?.content).toBe('Hello world!');
    expect(finalized.turns[0]?.steps[0]?.assistantMessageSeq).toBe(7);
    expect(finalized.waterline.promptTokens).toBe(10000);
    expect(finalized.waterline.cachedTokens).toBe(7500);
    expect(finalized.waterline.cacheHitRate).toBeCloseTo(0.75);
    expect(finalized.waterline.cumulativeCostUsd).toBeCloseTo(0.0042);
  });

  it('pairs tool/call, tool/approval, and tool/result by tool_call_id', () => {
    const base: SessionEvent[] = [
      ev(0, 'user/message', { content: 'Read paper', attachments: [], is_synthetic: false }),
      ev(1, 'turn/start', { turn_id: 't1', mode: 'standard' }),
      ev(2, 'step/start', { step: 0 }),
      ev(3, 'tool/call', { tool_call_id: 'c1', name: 'read', arguments: '{"path":"paper.md"}' }, 2000),
      ev(
        4,
        'tool/approval',
        { tool_call_id: 'c1', name: 'read', arguments: '{"path":"paper.md"}', reason: 'policy' },
        2050,
      ),
    ];

    const waiting = projectSessionUiState(base);
    expect(waiting.derivedStatus).toBe('awaiting_approval');
    expect(waiting.pendingApprovalCallId).toBe('c1');
    expect(waiting.turns[0]?.steps[0]?.toolCalls[0]?.status).toBe('awaiting_approval');

    const resumed = projectSessionUiState([
      ...base,
      ev(
        5,
        'tool/result',
        {
          tool_call_id: 'c1',
          name: 'read',
          content: '# Paper',
          is_error: false,
          artifacts: [],
          stops_turn: false,
        },
        2250,
      ),
      ev(6, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
    ]);

    expect(resumed.derivedStatus).toBe('idle');
    expect(resumed.pendingApprovalCallId).toBeNull();
    const call = resumed.turns[0]?.steps[0]?.toolCalls[0];
    expect(call?.status).toBe('success');
    expect(call?.durationMs).toBe(250);
    expect(call?.resultContent).toBe('# Paper');
  });

  it('hides rolled-back turns from chat stream while preserving them in annotatedEvents', () => {
    const events: SessionEvent[] = [
      ev(0, 'session/start', { mode: 'standard' }),
      ev(1, 'user/message', { content: 'First question' }),
      ev(2, 'assistant/message', { content: 'First answer', tool_calls: [] }),
      ev(3, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
      ev(4, 'user/message', { content: 'Mistake question' }),
      ev(5, 'assistant/message', { content: 'Mistake answer', tool_calls: [] }),
      ev(6, 'turn/end', { turn_id: 't2', stop_reason: 'stop' }),
      ev(7, 'turn/rolled_back', { target_user_seq: 4, reverted_to_seq: 3 }),
    ];

    const state = projectSessionUiState(events);
    expect(state.turns).toHaveLength(1);
    expect(state.turns[0]?.userContent).toBe('First question');
    expect(state.annotatedEvents).toHaveLength(8);
    expect(state.annotatedEvents.filter((a) => a.isRolledBack).map((a) => a.event.seq)).toEqual([
      4, 5, 6, 7,
    ]);
    expect(state.annotatedEvents[4]?.rolledBackBySeq).toBe(7);
  });

  it('inserts compaction divider and marks waterline as estimated until next usage', () => {
    const events: SessionEvent[] = [
      ev(0, 'user/message', { content: 'Long task' }),
      ev(1, 'llm/usage', {
        model: 'deepseek-chat',
        prompt_tokens: 96000,
        completion_tokens: 1000,
        cached_tokens: 60000,
        total_tokens: 97000,
        cost_usd: 0.02,
      }),
      ev(2, 'compaction/summary', {
        covers_to_seq: 1,
        pruned_calls: { c1: 'pruned', c2: 'pruned' },
        summary: 'Short rolling summary',
      }),
      ev(3, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
    ];

    const state = projectSessionUiState(events);
    const compactionItem = state.streamItems.find((i) => i.kind === 'compaction');
    expect(compactionItem?.kind).toBe('compaction');
    if (compactionItem?.kind === 'compaction') {
      expect(compactionItem.compaction.prunedCount).toBe(2);
      expect(compactionItem.compaction.coversToSeq).toBe(1);
    }
    expect(state.waterline.isEstimated).toBe(true);
    expect(state.waterline.promptTokens).toBeLessThan(96000);
  });

  it('settles forked sessions to idle when session/forked follows assistant/message without turn/end', () => {
    const events: SessionEvent[] = [
      ev(0, 'session/start', { mode: 'standard' }),
      ev(1, 'user/message', { content: 'Analyze paper' }),
      ev(2, 'turn/start', { turn_id: 't1', mode: 'standard' }),
      ev(3, 'step/start', { step: 0 }),
      ev(4, 'assistant/message', { content: 'Summary done.', tool_calls: [], finish_reason: 'stop' }),
      ev(5, 'session/forked', { from_session_id: 'src-1', at_seq: 4 }),
    ];

    const state = projectSessionUiState(events);
    expect(state.derivedStatus).toBe('idle');
    expect(state.turns[0]?.isRunning).toBe(false);
    expect(state.canRollback).toBe(true);
  });
});
