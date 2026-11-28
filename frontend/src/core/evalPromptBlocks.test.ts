import { describe, expect, it } from 'vitest';
import type { SessionEvent } from '@/types/events';
import { buildClientPromptView } from './evalPromptBlocks';

describe('evalPromptBlocks (offline isomorphic prompt projection)', () => {
  it('projects frozen system prefix, conversation turns, tool results, and tail injections', () => {
    const events: SessionEvent[] = [
      {
        seq: 0,
        type: 'config/snapshot',
        time_ms: 1000,
        data: { system_prompt: 'DETERMINISTIC SYSTEM', tools_hash: 'deadbeef', mode: 'standard' },
      },
      {
        seq: 1,
        type: 'user/message',
        time_ms: 1100,
        data: { content: 'Find Helios-KV TTFT', attachments: [], is_synthetic: false },
      },
      {
        seq: 2,
        type: 'context/injected',
        time_ms: 1150,
        data: { source: 'lorebook', key: 'metrics', content: 'Report ms accurately' },
      },
      {
        seq: 3,
        type: 'assistant/message',
        time_ms: 1200,
        data: {
          content: '',
          tool_calls: [{ id: 'tc1', function: { name: 'kb_search', arguments: '{"query":"Helios"}' } }],
        },
      },
      {
        seq: 4,
        type: 'tool/result',
        time_ms: 1250,
        data: { tool_call_id: 'tc1', name: 'kb_search', content: 'TTFT 195ms', is_error: false },
      },
    ];

    const view = buildClientPromptView('eval-syn_01-g2', events, 128_000);
    expect(view.blocks.filter((b) => b.cached_prefix).map((b) => b.category)).toEqual([
      'system_core',
      'tools_schema',
    ]);
    expect(view.blocks.some((b) => b.category === 'tail_injection')).toBe(true);
    expect(view.blocks.some((b) => b.role === 'tool' && b.content === 'TTFT 195ms')).toBe(true);
    expect(view.total_estimated_tokens).toBeGreaterThan(view.cached_prefix_tokens);
  });
});
