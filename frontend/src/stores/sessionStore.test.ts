import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/client';
import * as sse from '@/api/sse';
import type { MessageFeedbackReceipt, SessionDetailOut, SessionStatusOut } from '@/types/api';
import { useSessionStore } from './sessionStore';
import { useUiStore } from './uiStore';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((success, failure) => {
    resolve = success;
    reject = failure;
  });
  return { promise, resolve, reject };
}

function detail(id: string, title = id, patch: Partial<SessionDetailOut> = {}): SessionDetailOut {
  return { id, title, project_id: 'project', mode: 'standard', status: 'idle', feedback: [], ...patch } as SessionDetailOut;
}

describe('session selection and feedback', () => {
  beforeEach(() => {
    useSessionStore.getState().reset();
    useUiStore.getState().syncMode('standard');
    vi.spyOn(api, 'getEventsPageApi').mockResolvedValue({
      session_id: 'session', events: [], has_more: false, next_before: null, next_after: null, total_count: 0,
    });
    vi.spyOn(api, 'getSessionStatusApi').mockResolvedValue({ status: 'idle' } as SessionStatusOut);
    vi.spyOn(api, 'listSessionTurnsApi').mockResolvedValue([]);
  });

  afterEach(() => {
    useSessionStore.getState().reset();
    vi.restoreAllMocks();
  });

  it.each(['success', 'failure'])('keeps the second A when the first A settles with %s', async (settlement) => {
    const firstA = deferred<SessionDetailOut>();
    const lastA = deferred<SessionDetailOut>();
    const get = vi.spyOn(api, 'getSessionDetailApi')
      .mockReturnValueOnce(firstA.promise)
      .mockResolvedValueOnce(detail('B'))
      .mockReturnValueOnce(lastA.promise);
    const store = useSessionStore.getState();
    const first = store.selectSession('A');
    await store.selectSession('B');
    const last = store.selectSession('A');
    lastA.resolve(detail('A', 'Second A'));
    await last;
    expect(get.mock.calls[0]?.[1]?.aborted).toBe(true);
    if (settlement === 'failure') firstA.reject(new Error('Old A failed'));
    else firstA.resolve(detail('A', 'First A'));
    await first;
    expect(useSessionStore.getState().activeSessionDetail?.title).toBe('Second A');
    expect(useSessionStore.getState().streamError).toBeNull();
  });

  it('preserves a mode the user switches away from and back to during selection', async () => {
    const pending = deferred<SessionDetailOut>();
    vi.spyOn(api, 'getSessionDetailApi').mockReturnValue(pending.promise);
    const selection = useSessionStore.getState().selectSession('A');
    const initialRevision = useUiStore.getState().modeRevision;
    useUiStore.getState().setMode('plan');
    useUiStore.getState().setMode('standard');
    pending.resolve(detail('A', 'Selected', { mode: 'goal' }));
    await selection;
    expect(useUiStore.getState().mode).toBe('standard');
    expect(useUiStore.getState().modeRevision).toBe(initialRevision + 2);
  });

  it('silently handles all cancelled selection requests on page teardown', async () => {
    const abortable = (signal?: AbortSignal) => new Promise<never>((_, reject) => {
      signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    });
    vi.spyOn(api, 'getSessionDetailApi').mockImplementation((_id, signal) => abortable(signal));
    vi.mocked(api.getEventsPageApi).mockImplementation((_id, _params, signal) => abortable(signal));
    vi.mocked(api.getSessionStatusApi).mockImplementation((_id, signal) => abortable(signal));
    const store = useSessionStore.getState();
    const pending = store.selectSession('A');
    store.cancelSessionSelection();
    await expect(pending).resolves.toBeUndefined();
    expect(useSessionStore.getState()).toMatchObject({ loadingSession: false, streamError: null });
  });

  it('ignores a disconnected first A stream after a second A stream starts', async () => {
    const oldStream = deferred<number>();
    const newStream = deferred<number>();
    const reconnect = vi.spyOn(sse, 'streamReconnectSession')
      .mockReturnValueOnce(oldStream.promise)
      .mockReturnValueOnce(newStream.promise);
    vi.spyOn(api, 'getSessionDetailApi').mockImplementation(async (id) => detail(id));
    vi.mocked(api.getSessionStatusApi)
      .mockResolvedValueOnce({ status: 'running' } as SessionStatusOut)
      .mockResolvedValueOnce({ status: 'idle' } as SessionStatusOut)
      .mockResolvedValueOnce({ status: 'running' } as SessionStatusOut);
    const store = useSessionStore.getState();
    await store.selectSession('A');
    await store.selectSession('B');
    await store.selectSession('A');
    oldStream.reject(new Error('Old connection closed'));
    reconnect.mock.calls[0]?.[2].onReconnect?.(4, 12);
    await oldStream.promise.catch(() => undefined);
    expect(useSessionStore.getState()).toMatchObject({ isStreaming: true, reconnectingAttempt: 0, streamError: null });
    store.cancelSessionSelection();
    newStream.resolve(12);
  });

  it('restores submitted feedback on re-entry and saves revised content for the same reply', async () => {
    const submitted: MessageFeedbackReceipt = {
      recorded: true, feedback_id: '17', turn_id: 'turn', head_seq: 42,
      category: 'delivery_quality', expectation: 'Include a table.',
    };
    const revised: MessageFeedbackReceipt = { ...submitted, expectation: 'Include the units for each value.' };
    const get = vi.spyOn(api, 'getSessionDetailApi').mockResolvedValueOnce(detail('A', 'A', { feedback: [submitted] }));
    const post = vi.spyOn(api, 'recordMessageFeedbackApi').mockResolvedValue(revised);
    const store = useSessionStore.getState();
    await store.selectSession('A');
    expect(useSessionStore.getState().activeSessionDetail?.feedback).toEqual([submitted]);
    await store.saveMessageFeedback('A', {
      turn_id: 'turn', head_seq: 42, category: submitted.category, expectation: revised.expectation,
    });
    expect(post).toHaveBeenCalledWith('A', expect.objectContaining({ expectation: revised.expectation }));
    store.enterWelcomeMode();
    get.mockResolvedValueOnce(detail('A', 'A', { feedback: [revised] }));
    await store.selectSession('A');
    expect(useSessionStore.getState().activeSessionDetail?.feedback).toEqual([revised]);
  });
});
