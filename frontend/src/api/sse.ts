/**
 * Fetch-based SSE parser with 15s keepalive watchdog, AbortController support,
 * quick-start header discovery (X-Session-Id / X-Project-Id),
 * and automatic gapless GET /stream?after_seq={n} reconnect on transient network drops.
 */

import type { ApprovalRequest, QuickStartRequest, SendMessageRequest } from '@/types/api';
import type { SessionEvent } from '@/types/events';
import { getActiveCsrfToken, parseErrorResponse, ReverieApiError } from './client';

const HEARTBEAT_WATCHDOG_MS = 45_000;
const MAX_RECONNECT_ATTEMPTS = 4;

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

async function consumeSingleSseStream(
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
        if (typeof parsed.seq === 'number' && parsed.seq > lastSeq) {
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

  return { sawDone, lastSeq, resolvedSessionId: headerSessionId };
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
      const result = await consumeSingleSseStream(url, init, cursorSeq, handlers, signal);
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
