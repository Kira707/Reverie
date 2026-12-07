import { describe, expect, it } from 'vitest';
import type { SessionEvent, TodoItem } from '@/types/events';
import {
  formatCompactTokens,
  projectSessionUiState,
  resolveModelParamWarnings,
} from './eventProjector';

function ev<T extends SessionEvent['type']>(
  seq: number,
  type: T,
  data: Extract<SessionEvent, { type: T }>['data'],
  timeMs = 1_700_000_000_000 + seq * 100,
): SessionEvent {
  return { seq, type, time_ms: timeMs, data } as SessionEvent;
}

describe('eventProjector (pure deterministic projection)', () => {
  it('aggregates successful writes and edits by workspace path within each turn', () => {
    const events = [
      ev(1, 'user/message', { content: 'Update the workspace', attachments: [], is_synthetic: false }),
      ev(2, 'tool/call', { tool_call_id: 'w', name: 'write', arguments: '{"path":"./src//notes.md"}' }),
      ev(3, 'tool/result', {
        tool_call_id: 'w', name: 'write', is_error: false, content: 'Created src/notes.md (2 lines, 14 bytes).',
        ui_diff: '--- a/src/notes.md\n+++ b/src/notes.md\n@@ -0,0 +1,2 @@\n+-- heading\n+old\n',
      }),
      ev(4, 'step/start', { step: 1 }),
      ev(5, 'tool/call', { tool_call_id: 'e', name: 'edit', arguments: '{"path":"src/notes.md"}' }),
      ev(6, 'tool/result', {
        tool_call_id: 'e', name: 'edit', is_error: false, content: 'Edited src/notes.md: replaced 1 occurrence(s).',
        ui_diff: '--- a/src/notes.md\n+++ b/src/notes.md\n@@ -1,2 +1,2 @@\n--- heading\n+++ heading\n-old\n+new\n',
      }),
      ev(7, 'tool/result', {
        tool_call_id: 'failed', name: 'edit', is_error: true, content: 'Conflict',
        ui_diff: '--- a/failed.md\n+++ b/failed.md\n@@ -1 +1 @@\n-a\n+b\n',
      }),
      ev(8, 'tool/call', { tool_call_id: 'legacy', name: 'edit', arguments: '{"path":"./guide//intro.md"}' }),
      ev(9, 'tool/result', {
        tool_call_id: 'legacy', name: 'edit', is_error: false, content: 'Updated.',
        ui_diff: '@@ -1 +1,2 @@\n-old\n+new\n+next\n',
      }),
      ev(10, 'tool/result', {
        tool_call_id: 'empty', name: 'write', is_error: false, content: 'Created empty.md (0 lines, 0 bytes).',
        ui_diff: '',
      }),
      ev(11, 'tool/result', {
        tool_call_id: 'legacy-write', name: 'write', is_error: false, content: 'Created legacy.md (3 lines, 50 bytes).',
      }),
      ev(12, 'user/message', { content: 'Follow up', attachments: [], is_synthetic: false }),
      ev(13, 'tool/result', {
        tool_call_id: 'later', name: 'write', is_error: false, content: 'Updated src/notes.md (1 lines, 3 bytes).',
        ui_diff: '--- a/src/notes.md\n+++ b/src/notes.md\n@@ -1,2 +1 @@\n ++ heading\n-new\n',
      }),
    ];

    const { turns } = projectSessionUiState(events);
    expect(turns.map((turn) => turn.fileChanges)).toEqual([
      [
        { path: 'src/notes.md', status: 'created', added: 4, removed: 2 },
        { path: 'guide/intro.md', status: 'modified', added: 2, removed: 1 },
        { path: 'empty.md', status: 'created', added: 0, removed: 0 },
        { path: 'legacy.md', status: 'created', added: 3, removed: 0 },
      ],
      [{ path: 'src/notes.md', status: 'modified', added: 0, removed: 1 }],
    ]);
  });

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
    expect(call?.durationMs).toBeNull();
    expect(call?.resultContent).toBe('# Paper');

    const confirmed = projectSessionUiState([
      ...base,
      ev(5, 'interaction/resolved', {
        call_id: 'c1', suspension_id: 'approval-1', kind: 'approval', request_seq: 4, resolution: 'approved',
      }, 6050),
      ev(6, 'tool/result', {
        tool_call_id: 'c1', name: 'read', content: '# Paper', is_error: false, execution_ms: 23,
      }, 6100),
    ]);
    const timed = confirmed.turns[0]?.steps[0]?.toolCalls[0];
    expect(timed?.approvalWaitMs).toBe(4000);
    expect(timed?.durationMs).toBe(23);
  });

  it.each([
    ev(7, 'turn/end', { turn_id: 't1', stop_reason: 'error', outcome: 'failed' }),
    ev(7, 'turn/end', { turn_id: 't1', stop_reason: 'stop', outcome: 'completed' }),
    ev(7, 'turn/end', { turn_id: 't1', stop_reason: 'interrupted', outcome: 'interrupted' }),
    ev(7, 'agent/error', { stage: 'runtime', message: 'Agent failed.' }),
  ])('closes pending tool cards on $type ($data.stop_reason)', (terminal) => {
    const events = [
      ev(0, 'user/message', { content: 'Fetch two pages' }),
      ev(1, 'turn/start', { turn_id: 't1', mode: 'standard' }),
      ev(2, 'tool/call', { tool_call_id: 'done', name: 'web_fetch', arguments: '{}' }),
      ev(3, 'tool/result', { tool_call_id: 'done', name: 'web_fetch', content: 'Fetched.', is_error: false }),
      ev(4, 'tool/call', { tool_call_id: 'pending', name: 'web_fetch', arguments: '{}' }),
      ev(5, 'step/start', { step: 1 }),
      ev(6, 'tool/approval', { tool_call_id: 'waiting', name: 'run_python', arguments: '{}', reason: 'policy' }),
      terminal,
    ];
    const projection = projectSessionUiState(events);
    const [done, pending, waiting] = projection.turns[0]!.steps.flatMap((step) => step.toolCalls);
    expect(done).toMatchObject({ status: 'success', resultContent: 'Fetched.' });
    expect(pending).toMatchObject({ status: 'error', isError: true, endedAtMs: terminal.time_ms });
    expect(waiting).toMatchObject({ status: 'error', isError: true });
    expect(projection.pendingApprovalCallId).toBeNull();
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

  it('restores a checkpoint checklist after a newer update is reverted', () => {
    const todos: TodoItem[] = [{ id: 'verify', content: 'Verify the document', status: 'in_progress' }];
    const events = [
      ev(5, 'compaction/summary', { covers_to_seq: 2, tier: 'l2', todos, summary: 'Handoff' }),
      ev(6, 'user/message', { content: 'Clear the checklist' }),
      ev(7, 'tool/result', { tool_call_id: 'todo', name: 'todo_write', content: '', todos: [], is_error: false }),
    ];
    expect(projectSessionUiState(events).turns.at(-1)?.todos).toEqual([]);
    expect(projectSessionUiState([
      ...events, ev(8, 'turn/rolled_back', { target_user_seq: 6, reverted_to_seq: 5 }),
    ]).turns.at(-1)?.todos).toEqual(todos);
  });

  it('removes the Goal monitor after completion and leaves the checklist on its original turn', () => {
    const todos: TodoItem[] = [{ id: 'verify', content: 'Verify report.pdf', status: 'in_progress' }];
    const progress = {
      steps_used: 1, max_steps: 5, cost_usd: 0.01, max_cost_usd: 1,
      consecutive_errors: 0, max_consecutive_errors: 3, completed: false, tripped_breaker: null,
    };
    const running = [
      ev(0, 'session/start', { mode: 'goal' }),
      ev(1, 'user/message', { content: 'Verify the report' }),
      ev(2, 'turn/start', { turn_id: 'goal-turn', mode: 'goal' }),
      ev(3, 'tool/result', { tool_call_id: 'todo1', name: 'todo_write', content: '', todos, is_error: false }),
      ev(4, 'step/end', { turn_id: 'goal-turn', step: 1, stopped: false, goal_progress: progress }),
    ];
    expect(projectSessionUiState(running).activeTaskTurn).toMatchObject({
      turnId: 'goal-turn', goalProgress: progress, todos,
    });

    const finalTodos: TodoItem[] = [
      { ...todos[0]!, status: 'completed' },
      { id: 'optional', content: 'Check optional appendix', status: 'cancelled' },
    ];
    const finalProgress = { ...progress, steps_used: 2, completed: true };
    const finished = [
      ...running,
      ev(5, 'user/message', { turn_id: 'goal-turn', content: 'Continue toward the goal', is_synthetic: true }),
      ev(6, 'tool/result', { tool_call_id: 'todo2', name: 'todo_write', content: '', todos: finalTodos, is_error: false }),
      ev(7, 'turn/end', { turn_id: 'goal-turn', stop_reason: 'tool_stop', goal_progress: finalProgress }),
    ];
    expect(projectSessionUiState(finished).activeTaskTurn).toBeNull();
    expect(projectSessionUiState([...finished, ev(8, 'user/message', { content: 'Thanks' })]).activeTaskTurn).toBeNull();

    const next = projectSessionUiState([
      ...finished,
      ev(8, 'mode/changed', { from_mode: 'goal', to_mode: 'standard' }),
      ev(9, 'user/message', { content: 'What is the time?' }),
      ev(10, 'turn/start', { turn_id: 'ordinary-turn', mode: 'standard' }),
      ev(11, 'compaction/summary', { covers_to_seq: 10, todos: finalTodos, summary: 'History' }),
    ]);
    expect(next.activeTaskTurn).toBeNull();
    expect(next.turns[0]).toMatchObject({
      turnId: 'goal-turn', mode: 'goal', goalProgress: finalProgress, todos: finalTodos,
    });
    expect(next.turns[1]).toMatchObject({
      turnId: 'ordinary-turn', mode: 'standard', goalProgress: null, todos: [], planPhase: null,
    });
  });

  it.each(['error', 'interrupted'])('clears a Plan monitor on %s and keeps its phase on the original turn', (stopReason) => {
    const events = [
      ev(0, 'user/message', { content: 'Plan the work' }),
      ev(1, 'turn/start', { turn_id: 'plan-turn', mode: 'plan', plan_phase: 'plan_drafting' }),
      ev(2, 'plan/approved', { turn_id: 'plan-turn', plan_phase: 'plan_approved' }),
    ];
    expect(projectSessionUiState(events).activeTaskTurn?.planPhase).toBe('plan_approved');
    const ended = projectSessionUiState([
      ...events,
      ev(3, 'turn/end', { turn_id: 'plan-turn', stop_reason: stopReason, outcome: stopReason }),
      ev(4, 'mode/changed', { from_mode: 'plan', to_mode: 'standard' }),
      ev(5, 'user/message', { content: 'Hello' }),
      ev(6, 'turn/start', { turn_id: 'ordinary-turn', mode: 'standard' }),
    ]);
    expect(ended.activeTaskTurn).toBeNull();
    expect(ended.turns.map((turn) => turn.planPhase)).toEqual(['plan_approved', null]);
  });

  it('projects Plan approval proposals, Goal progress, Subagent links, and RAG citations', () => {
    const events: SessionEvent[] = [
      ev(0, 'session/start', { mode: 'plan' }),
      ev(1, 'user/message', { content: 'Design experiment' }),
      ev(2, 'turn/start', { turn_id: 't1', mode: 'plan' }),
      ev(3, 'step/start', { step: 0 }),
      ev(4, 'tool/call', {
        tool_call_id: 'plan-1',
        name: 'submit_plan',
        arguments: JSON.stringify({
          title: 'Benchmark Pipeline',
          steps: ['Index corpus', 'Run eval'],
          risks: ['High latency'],
        }),
      }),
      ev(5, 'tool/approval', {
        tool_call_id: 'plan-1',
        name: 'submit_plan',
        arguments: JSON.stringify({
          title: 'Benchmark Pipeline',
          steps: ['Index corpus', 'Run eval'],
          risks: ['High latency'],
        }),
        reason: 'Approve plan to unlock write/exec',
      }),
    ];

    const pendingPlan = projectSessionUiState(events);
    expect(pendingPlan.isPlanPendingApproval).toBe(true);
    expect(pendingPlan.pendingApprovalItem?.planProposal?.title).toBe('Benchmark Pipeline');
    expect(pendingPlan.pendingApprovalItem?.planProposal?.steps).toEqual(['Index corpus', 'Run eval']);
    expect(pendingPlan.planApproved).toBe(false);
    expect(pendingPlan.collaborationStatus).toBe('awaiting_plan');
    expect(pendingPlan.activeTaskTurn?.turnId).toBe('t1');

    const resumed = projectSessionUiState([
      ...events,
      ev(6, 'interaction/resolved', {
        suspension_id: 'susp-plan', call_id: 'plan-1', request_seq: 5, resolution: 'approved', kind: 'approval',
      }),
      ev(7, 'interaction/consumed', { call_id: 'plan-1', turn_id: 't1', request_seq: 5 }),
      ev(8, 'plan/approved', { call_id: 'plan-1', turn_id: 't1' }),
    ]);
    expect(resumed.activeTaskTurn).toMatchObject({ turnId: 't1', isRunning: true, planPhase: 'plan_approved' });

    const completed = projectSessionUiState([
      ...events,
      ev(6, 'tool/result', {
        tool_call_id: 'plan-1',
        name: 'submit_plan',
        content: 'Plan approved',
        is_error: false,
      }),
      ev(7, 'tool/call', {
        tool_call_id: 'kb-1',
        name: 'kb_search',
        arguments: '{"query":"RRF"}',
      }),
      ev(8, 'tool/result', {
        tool_call_id: 'kb-1',
        name: 'kb_search',
        content: '[ref:chk_01 | paper.md | p.2 | L10-L20]',
        is_error: false,
        citations: [
          {
            chunk_id: 'chk_01',
            doc_name: 'paper.md',
            page_no: 2,
            parsed_path: '.parsed/paper.md',
            start_line: 10,
            end_line: 20,
            snippet: 'Hybrid RAG combines BM25 and vector recall via RRF.',
            vector_score: 0.88,
            fts_score: 0.72,
            rrf_score: 0.032,
            rerank_score: 0.94,
          },
        ],
      }),
      ev(9, 'tool/call', {
        tool_call_id: 'sub-1',
        name: 'subagent',
        arguments: '{"agent_role":"analyst","task":"check table"}',
      }),
      ev(10, 'subagent/start', {
        child_session_id: 'child-uuid-1234',
        agent: 'analyst',
        task: 'check table',
      }),
      ev(11, 'subagent/end', {
        child_session_id: 'child-uuid-1234',
        agent: 'analyst',
        steps: 3,
        timed_out: false,
        usage: { total_tokens: 1800 },
      }),
      ev(12, 'tool/result', {
        tool_call_id: 'sub-1',
        name: 'subagent',
        content: 'Subagent finished',
        is_error: false,
      }),
      ev(13, 'tool/call', {
        tool_call_id: 'goal-1',
        name: 'complete_goal',
        arguments: '{"summary":"All verified"}',
      }),
      ev(14, 'tool/result', {
        tool_call_id: 'goal-1',
        name: 'complete_goal',
        content: 'Goal completed: All verified',
        is_error: false,
        stops_turn: true,
      }),
      ev(15, 'turn/end', {
        turn_id: 't1',
        stop_reason: 'tool_stop',
        goal_progress: {
          steps_used: 4,
          max_steps: 25,
          cost_usd: 0.04,
          max_cost_usd: 1.0,
          consecutive_errors: 0,
          max_consecutive_errors: 3,
          completed: true,
          tripped_breaker: null,
        },
      }),
    ]);

    expect(completed.planApproved).toBe(true);
    expect(completed.goalCompleted).toBe(true);
    expect(completed.turns[0]?.goalProgress?.steps_used).toBe(4);
    expect(completed.citationsByChunkId['chk_01']?.parsed_path).toBe('.parsed/paper.md');
    const subCall = completed.turns[0]?.steps[0]?.toolCalls.find((t) => t.id === 'sub-1');
    expect(subCall?.childSessionId).toBe('child-uuid-1234');
    expect(subCall?.subagentSteps).toBe(3);
    expect(subCall?.subagentTokens).toBe(1800);
  });

  it('keeps separately delegated roles, live usage and early results on their own cards', () => {
    const wave = { batch_seq: 1, read_wave_start: 0, subagent_wave_size: 2 };
    const state = projectSessionUiState([
      ev(0, 'user/message', { content: 'Inspect the workspace' }),
      ev(1, 'tool/call', { name: 'subagent', tool_call_id: 'explore', arguments: '{}', ...wave }),
      ev(2, 'tool/call', { name: 'subagent', tool_call_id: 'review', arguments: '{}', ...wave }),
      ev(3, 'subagent/start', { call_id: 'review', child_session_id: 'review-child', agent: 'review' }),
      ev(4, 'subagent/start', { call_id: 'explore', child_session_id: 'explore-child', agent: 'explore' }),
      ev(5, 'subagent/progress', { call_id: 'explore', child_session_id: 'explore-child', steps: 1, total_tokens: 420 }),
      ev(6, 'subagent/end', { call_id: 'review', child_session_id: 'review-child', steps: 2,
        usage: { total_tokens: 960 }, status: 'completed', summary: { complete: true, findings: 'Checked the boundary.' } }),
    ]);
    const [explore, review] = state.turns[0]!.steps[0]!.toolCalls;
    expect(explore).toMatchObject({ childSessionId: 'explore-child', subagentRole: 'explore',
      subagentSteps: 1, subagentTokens: 420, subagentStatus: null, readWave: { delegated: true, size: 2 } });
    expect(review).toMatchObject({ childSessionId: 'review-child', subagentRole: 'review', subagentSteps: 2,
      subagentTokens: 960, subagentStatus: 'completed', subagentSummary: { findings: 'Checked the boundary.' } });
  });

  it('keeps the final Goal reply addressable when its report shares the earlier tool step', () => {
    const state = projectSessionUiState([
      ev(0, 'user/message', { content: 'Verify the result', turn_id: 'goal-turn' }),
      ev(1, 'assistant/message', { content: null, tool_calls: [{ id: 'done', name: 'complete_goal' }] }),
      ev(2, 'tool/call', { name: 'complete_goal', tool_call_id: 'done', arguments: '{}' }),
      ev(3, 'assistant/message', { content: 'Verified result.', tool_calls: [], finish_reason: 'stop' }),
      ev(4, 'turn/end', { turn_id: 'goal-turn', stop_reason: 'goal_completed' }),
    ]);
    expect(state.turns[0]!.steps[0]).toMatchObject({
      assistantMessageSeq: 3, assistantUsedTools: false, toolCalls: [expect.objectContaining({ id: 'done' })],
    });
  });

  it('surfaces ParameterResolver warnings for incompatible model parameters', () => {
    const o3Warnings = resolveModelParamWarnings('o3-mini', {
      temperature: 0.7,
      max_tokens: 4096,
    });
    expect(o3Warnings.map((w) => `${w.param}:${w.action}`)).toEqual([
      'temperature:stripped',
      'max_tokens:renamed',
    ]);

    const dsWarnings = resolveModelParamWarnings('deepseek-chat', {}, 'high');
    expect(dsWarnings.map((w) => `${w.param}:${w.action}`)).toEqual([
      'reasoning_effort:stripped',
    ]);
  });

  it('projects autonomous mode/changed events onto the active turn and updates activeMode', () => {
    const events: SessionEvent[] = [
      ev(0, 'session/start', { mode: 'standard' }),
      ev(1, 'user/message', { content: 'Plan and verify this architecture' }),
      ev(2, 'mode/changed', {
        from_mode: 'standard',
        to_mode: 'goal',
        trigger: 'agent',
        reason: 'Multi-step verification required',
      }),
      ev(3, 'assistant/message', { content: 'Switched to goal mode.', tool_calls: [] }),
      ev(4, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
    ];

    const state = projectSessionUiState(events);
    expect(state.activeMode).toBe('goal');
    expect(state.turns[0]?.mode).toBe('goal');
    expect(state.turns[0]?.modeChanges).toHaveLength(1);
    expect(state.turns[0]?.modeChanges[0]?.trigger).toBe('agent');
    expect(state.turns[0]?.modeChanges[0]?.toMode).toBe('goal');
  });

  it('settles conversation-only historical turns without turn/end when sessionStatus is idle', () => {
    const events: SessionEvent[] = [
      ev(1, 'user/message', { content: 'Hello' }),
      ev(2, 'assistant/message', { content: 'Hi there!', tool_calls: [], finish_reason: 'stop' }),
    ];

    const settled = projectSessionUiState(events, { sessionStatus: 'idle' });
    expect(settled.derivedStatus).toBe('idle');
    expect(settled.turns[0]?.isRunning).toBe(false);
    expect(settled.turns[0]?.steps[0]?.contentStreaming).toBe(false);
  });

  it('uses 1M window for deepseek-v4.1-flash and ignores non-step llm/usage for waterline', () => {
    const events: SessionEvent[] = [
      ev(0, 'user/message', { content: 'Analyze long doc' }),
      ev(1, 'llm/usage', {
        model: 'deepseek-v4.1-flash',
        purpose: 'step',
        prompt_tokens: 2900,
        completion_tokens: 400,
        cached_tokens: 1200,
        total_tokens: 3300,
        cost_usd: 0.002,
      }),
      ev(2, 'llm/usage', {
        model: 'deepseek-v4.1-flash',
        purpose: 'subagent',
        prompt_tokens: 85000,
        completion_tokens: 600,
        cached_tokens: 0,
        total_tokens: 85600,
        cost_usd: 0.05,
      }),
      ev(3, 'llm/usage', {
        model: 'deepseek-v4.1-flash',
        purpose: 'goal_report',
        prompt_tokens: 12000,
        completion_tokens: 300,
        cached_tokens: 0,
        total_tokens: 12300,
        cost_usd: 0.01,
      }),
      ev(4, 'turn/end', { turn_id: 't1', stop_reason: 'stop' }),
    ];

    const state = projectSessionUiState(events);
    expect(state.waterline.contextWindow).toBe(1_000_000);
    expect(formatCompactTokens(state.waterline.contextWindow)).toBe('1M');
    expect(state.waterline.promptTokens).toBe(2900);
    expect(state.waterline.cumulativeTokens).toBe(3300 + 85600 + 12300);
    expect(state.waterline.cumulativeCostUsd).toBeCloseTo(0.062);
  });

  it('projects interaction/question, interaction/resolved, plan/approved, goal/completion, and turn truncation', () => {
    const waiting = projectSessionUiState([
      ev(0, 'user/message', { content: 'Help me deploy' }),
      ev(1, 'turn/start', { turn_id: 't1', mode: 'goal' }),
      ev(2, 'interaction/question', {
        suspension_id: 'susp-q1',
        call_id: 'ask-1',
        questions: [
          {
            id: 'region',
            question: 'Which region?',
            options: ['cn-beijing', 'us-east'],
            multi_select: false,
            allow_free_text: false,
          },
        ],
      }),
    ]);

    expect(waiting.derivedStatus).toBe('awaiting_input');
    expect(waiting.pendingQuestionItem?.suspensionId).toBe('susp-q1');

    const resolved = projectSessionUiState([
      ev(0, 'user/message', { content: 'Help me deploy' }),
      ev(1, 'turn/start', { turn_id: 't1', mode: 'goal' }),
      ev(2, 'interaction/question', {
        suspension_id: 'susp-q1',
        call_id: 'ask-1',
        questions: [
          {
            id: 'region',
            question: 'Which region?',
            options: ['cn-beijing', 'us-east'],
            multi_select: false,
            allow_free_text: false,
          },
        ],
      }),
      ev(3, 'interaction/resolved', {
        suspension_id: 'susp-q1',
        call_id: 'ask-1',
        kind: 'question',
        resolution: 'answered',
        request_seq: 2,
        payload: { answers: { region: 'cn-beijing' } },
      }),
      ev(4, 'plan/approved', { call_id: 'p-1' }),
      ev(5, 'goal/completion', {
        summary: 'Deployed cleanly to cn-beijing',
        evidence: ['healthcheck=200'],
        report_status: 'reported',
      }),
      ev(6, 'turn/end', {
        turn_id: 't1',
        stop_reason: 'max_tokens',
        outcome: 'completed',
        finish_reason: 'length',
        truncated: true,
      }),
    ]);

    expect(resolved.derivedStatus).toBe('idle');
    expect(resolved.pendingQuestionItem).toBeNull();
    expect(resolved.planApproved).toBe(true);
    expect(resolved.goalCompleted).toBe(true);
    expect(resolved.latestGoalCompletion?.summary).toBe('Deployed cleanly to cn-beijing');
    expect(resolved.turns[0]?.questionItems[0]?.status).toBe('answered');
    expect(resolved.turns[0]?.truncated).toBe(true);
    expect(resolved.turns[0]?.finishReason).toBe('length');
  });

  it('shows the current Plan epoch and distinguishes a blocked turn from review', () => {
    const draft = ev(1, 'turn/start', { turn_id: 'one', mode: 'plan', mode_epoch_id: 'epoch-1' });
    const approval = ev(2, 'plan/approved', { mode_epoch_id: 'epoch-1', plan_phase: 'plan_approved' });
    expect(projectSessionUiState([draft]).collaborationStatus).toBe('drafting_plan');
    expect(projectSessionUiState([draft, approval]).collaborationStatus).toBe('executing_plan');

    const next = ev(3, 'turn/start', { turn_id: 'two', mode: 'plan', mode_epoch_id: 'epoch-2' });
    expect(projectSessionUiState([draft, approval, next]).planPhase).toBe('plan_drafting');
    const blocked = ev(4, 'turn/end', { turn_id: 'two', outcome: 'blocked', stop_reason: 'quota_exceeded' });
    expect(projectSessionUiState([draft, approval, next, blocked]).collaborationStatus).toBe('blocked');
  });
});
