/**
 * Channel 1 — Session Event SSE parser with:
 * - 15s keepalive watchdog & AbortController cancellation
 * - quick-start header discovery (X-Session-Id / X-Project-Id)
 * - seq continuity gap self-healing via GET /events/page?conversation_only=false
 * - unified interaction resolution via POST /interactions/{suspension_id}/resolve
 * - automatic gapless GET /stream?after_seq={n} reconnect on transient network drops
 */

import type {
  ApprovalRequest,
  QuickStartRequest,
  ResolveInteractionRequest,
  SendMessageRequest,
} from '@/types/api';
import type { SessionEvent } from '@/types/events';
import {
  getActiveCsrfToken,
  getEventsPageApi,
  parseErrorResponse,
  ReverieApiError,
} from './client';

const HEARTBEAT_WATCHDOG_MS = 45_000;
const MAX_RECONNECT_ATTEMPTS = 4;
const MAX_GAP_FILL_PAGES = 10;

export interface StreamHandlers {
  onEvent: (event: SessionEvent) => void;
  onSessionResolved?: (meta: { sessionId: string; projectId: string | null }) => void;
  onPing?: () => void;
  onReconnect?: (attempt: number, afterSeq: number) => void;
  onDone?: () => void;
}

interface SingleStreamResult {
  sawDone: boolean;
  lastSeq: number;
  resolvedSessionId: string | null;
}

async function backfillSeqGap(
  sessionId: string,
  afterSeq: number,
  targetSeq: number,
  onEvent: (event: SessionEvent) => void,
  signal?: AbortSignal,
): Promise<number> {
  let cursor = afterSeq;
  for (let pageIdx = 0; pageIdx < MAX_GAP_FILL_PAGES; pageIdx += 1) {
    if (signal?.aborted || cursor >= targetSeq - 1) break;
    const page = await getEventsPageApi(sessionId, {
      after: cursor,
      limit: 200,
      conversation_only: false,
    });
    if (!page.events.length) break;
    const ordered = [...page.events].sort((a, b) => a.seq - b.seq);
    let progressed = false;
    for (const ev of ordered) {
      if (ev.seq <= cursor) continue;
      if (ev.seq >= targetSeq) break;
      cursor = ev.seq;
      progressed = true;
      onEvent(ev);
    }
    if (!progressed || !page.has_more) break;
  }
  return cursor;
}

async function consumeSingleSseStream(
  knownSessionId: string | null,
  url: string,
  init: RequestInit,
  initialLastSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<SingleStreamResult> {
  const headers = new Headers(init.headers);
  headers.set('Accept', 'text/event-stream');

  const method = (init.method ?? 'GET').toUpperCase();
  if (method !== 'GET') {
    if (init.body !== undefined && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }
    const csrf = getActiveCsrfToken();
    if (csrf && !headers.has('X-CSRF-Token')) {
      headers.set('X-CSRF-Token', csrf);
    }
  }

  const res = await fetch(url, {
    ...init,
    method,
    headers,
    credentials: 'include',
    signal,
  });

  if (!res.ok) {
    throw await parseErrorResponse(res);
  }

  const headerSessionId = res.headers.get('X-Session-Id');
  const headerProjectId = res.headers.get('X-Project-Id');
  let activeSessionId = headerSessionId || knownSessionId;
  if (headerSessionId) {
    handlers.onSessionResolved?.({
      sessionId: headerSessionId,
      projectId: headerProjectId,
    });
  }

  if (!res.body) {
    throw new ReverieApiError(500, 'stream_unavailable', 'Response body is not readable');
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');

  let buffer = '';
  let lastSeq = initialLastSeq;
  let sawDone = false;
  let watchdogTimer: ReturnType<typeof setTimeout> | null = null;
  let timedOut = false;

  const resetWatchdog = () => {
    if (watchdogTimer !== null) {
      clearTimeout(watchdogTimer);
    }
    watchdogTimer = setTimeout(() => {
      timedOut = true;
      void reader.cancel('SSE heartbeat watchdog timeout');
    }, HEARTBEAT_WATCHDOG_MS);
  };

  resetWatchdog();

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      resetWatchdog();
      buffer += decoder.decode(value, { stream: true });

      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? '';

      for (const frame of frames) {
        const lines = frame.split(/\r?\n/);
        const dataLines: string[] = [];
        for (const rawLine of lines) {
          if (rawLine.startsWith(':')) {
            handlers.onPing?.();
            continue;
          }
          if (rawLine.startsWith('data:')) {
            dataLines.push(rawLine.slice(5).trimStart());
          }
        }
        if (dataLines.length === 0) continue;

        const payload = dataLines.join('\n').trim();
        if (!payload) continue;
        if (payload === '[DONE]') {
          sawDone = true;
          continue;
        }

        const parsed = JSON.parse(payload) as SessionEvent;
        if (
          parsed.type === 'session/start' &&
          !activeSessionId &&
          parsed.data.session &&
          typeof parsed.data.session.id === 'string'
        ) {
          activeSessionId = parsed.data.session.id;
        }

        if (typeof parsed.seq === 'number' && parsed.seq > lastSeq) {
          // ISS-FB07: Self-heal any non-contiguous seq gap via full events page before applying current event
          if (lastSeq >= 0 && parsed.seq > lastSeq + 1 && activeSessionId) {
            try {
              lastSeq = await backfillSeqGap(
                activeSessionId,
                lastSeq,
                parsed.seq,
                handlers.onEvent,
                signal,
              );
            } catch {
              // Proceed with live stream if gap backfill transiently fails
            }
          }
          lastSeq = parsed.seq;
          handlers.onEvent(parsed);
        }
      }
    }

    if (timedOut) {
      throw new Error('SSE heartbeat timeout');
    }
  } finally {
    if (watchdogTimer !== null) {
      clearTimeout(watchdogTimer);
    }
    try {
      reader.releaseLock();
    } catch {
      // Ignore already released lock
    }
  }

  return { sawDone, lastSeq, resolvedSessionId: activeSessionId };
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

async function runWithGaplessReconnect(
  initialSessionId: string | null,
  initialUrl: string,
  initialInit: RequestInit,
  initialAfterSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  let cursorSeq = initialAfterSeq;
  let sessionId = initialSessionId;
  let attempt = 0;

  while (true) {
    const isInitial = attempt === 0;
    if (!isInitial && !sessionId) {
      handlers.onDone?.();
      return cursorSeq;
    }
    const url = isInitial
      ? initialUrl
      : `/api/sessions/${encodeURIComponent(sessionId!)}/stream?after_seq=${cursorSeq}`;
    const init: RequestInit = isInitial ? initialInit : { method: 'GET' };

    try {
      const result = await consumeSingleSseStream(
        sessionId,
        url,
        init,
        cursorSeq,
        handlers,
        signal,
      );
      if (result.resolvedSessionId) {
        sessionId = result.resolvedSessionId;
      }
      cursorSeq = result.lastSeq;
      if (result.sawDone || signal?.aborted) {
        handlers.onDone?.();
        return cursorSeq;
      }
      attempt += 1;
      if (attempt > MAX_RECONNECT_ATTEMPTS || !sessionId) {
        handlers.onDone?.();
        return cursorSeq;
      }
      handlers.onReconnect?.(attempt, cursorSeq);
      await delay(Math.min(400 * 2 ** (attempt - 1), 3000), signal);
    } catch (err) {
      if (isAbortError(err) || signal?.aborted) {
        return cursorSeq;
      }
      if (err instanceof ReverieApiError && err.status >= 400 && err.status < 500) {
        throw err;
      }
      attempt += 1;
      if (attempt > MAX_RECONNECT_ATTEMPTS || !sessionId) {
        throw err;
      }
      handlers.onReconnect?.(attempt, cursorSeq);
      await delay(Math.min(500 * 2 ** (attempt - 1), 4000), signal);
    }
  }
}

export function streamQuickStartSession(
  payload: QuickStartRequest,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  return runWithGaplessReconnect(
    null,
    '/api/sessions/quick-start',
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    -1,
    handlers,
    signal,
  );
}

export function streamSendMessage(
  sessionId: string,
  payload: SendMessageRequest,
  afterSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  return runWithGaplessReconnect(
    sessionId,
    `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    afterSeq,
    handlers,
    signal,
  );
}

export function streamReconnectSession(
  sessionId: string,
  afterSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  return runWithGaplessReconnect(
    sessionId,
    `/api/sessions/${encodeURIComponent(sessionId)}/stream?after_seq=${afterSeq}`,
    { method: 'GET' },
    afterSeq,
    handlers,
    signal,
  );
}

export function streamResolveInteraction(
  sessionId: string,
  suspensionId: string,
  payload: ResolveInteractionRequest,
  afterSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  return runWithGaplessReconnect(
    sessionId,
    `/api/sessions/${encodeURIComponent(sessionId)}/interactions/${encodeURIComponent(suspensionId)}/resolve`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    afterSeq,
    handlers,
    signal,
  );
}

export function streamSubmitApproval(
  sessionId: string,
  callId: string,
  payload: ApprovalRequest,
  afterSeq: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<number> {
  return runWithGaplessReconnect(
    sessionId,
    `/api/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(callId)}`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    afterSeq,
    handlers,
    signal,
  );
}
