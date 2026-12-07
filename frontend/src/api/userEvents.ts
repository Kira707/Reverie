/**
 * Channel 2 — Authenticated User-Level Global Notification Stream (`GET /api/events`).
 * Parses named SSE frames (`event:` + `data:`):
 *  - stream/ready
 *  - session.status_changed (USR-14 real-time cross-session dot & hover status sync)
 *  - project.files_changed  (USR-18 real-time file tree & preview refresh)
 *  - stream/resync_required (slow-consumer overflow recovery with backoff + full snapshot sync)
 */

import type { SessionStatus, SessionTaskState } from '@/types/api';

const HEARTBEAT_WATCHDOG_MS = 45_000;
const BASE_RETRY_MS = 1000;
const MAX_RETRY_MS = 15_000;

export interface SessionStatusChangedPayload {
  v: number;
  session_id: string;
  project_id: string;
  op: 'upsert' | 'delete' | string;
  status: SessionStatus | string;
  task_state: SessionTaskState;
  has_unread: boolean;
  updated_at: string;
  title?: string;
  reason?: string;
}

export interface ProjectFilesChangedPayload {
  v: number;
  project_id: string;
  files_revision: number;
  op: string;
}

export interface UserEventsHandlers {
  onReady?: (isReconnect: boolean) => void;
  onSessionStatusChanged?: (payload: SessionStatusChangedPayload) => void;
  onProjectFilesChanged?: (payload: ProjectFilesChangedPayload) => void;
  onMemoryChanged?: () => void;
  onResyncRequired?: () => void;
  onUnauthorized?: () => void;
}

function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

/**
 * Subscribe to GET /api/events and automatically reconnect with exponential backoff
 * until the returned cleanup function is called or HTTP 401 is encountered.
 */
export function subscribeUserEvents(handlers: UserEventsHandlers): () => void {
  let controller = new AbortController();
  let disposed = false;
  let paused = false;
  let hasConnectedOnce = false;
  let loopGeneration = 0;

  const startLoop = () => {
    const gen = ++loopGeneration;
    const localController = new AbortController();
    controller = localController;

    const runLoop = async () => {
      let attempt = 0;

      while (!disposed && !paused && gen === loopGeneration && !localController.signal.aborted) {
        let watchdogTimer: ReturnType<typeof setTimeout> | null = null;
        let resyncTriggered = false;

        try {
          const res = await fetch('/api/events', {
            method: 'GET',
            headers: { Accept: 'text/event-stream' },
            credentials: 'include',
            signal: localController.signal,
          });

          if (res.status === 401 || res.status === 403) {
            handlers.onUnauthorized?.();
            return;
          }

          if (!res.ok || !res.body) {
            throw new Error(`User events HTTP ${res.status}`);
          }

          const reader = res.body.getReader();
          const decoder = new TextDecoder('utf-8');
          let buffer = '';

          const resetWatchdog = () => {
            if (watchdogTimer !== null) clearTimeout(watchdogTimer);
            watchdogTimer = setTimeout(() => {
              void reader.cancel('user-events watchdog timeout');
            }, HEARTBEAT_WATCHDOG_MS);
          };

          resetWatchdog();

          try {
            while (!disposed && !paused && gen === loopGeneration && !localController.signal.aborted) {
              const { value, done } = await reader.read();
              if (done) break;
              resetWatchdog();
              buffer += decoder.decode(value, { stream: true });

              const frames = buffer.split(/\r?\n\r?\n/);
              buffer = frames.pop() ?? '';

              for (const frame of frames) {
                const lines = frame.split(/\r?\n/);
                let eventName = 'message';
                const dataLines: string[] = [];

                for (const rawLine of lines) {
                  if (rawLine.startsWith(':')) continue;
                  if (rawLine.startsWith('event:')) {
                    eventName = rawLine.slice(6).trim();
                  } else if (rawLine.startsWith('data:')) {
                    dataLines.push(rawLine.slice(5).trimStart());
                  }
                }

                if (dataLines.length === 0) continue;
                const rawData = dataLines.join('\n').trim();
                if (!rawData) continue;

                let parsed: unknown;
                try {
                  parsed = JSON.parse(rawData);
                } catch {
                  continue;
                }

                if (eventName === 'stream/ready') {
                  const isReconnect = hasConnectedOnce;
                  hasConnectedOnce = true;
                  attempt = 0;
                  handlers.onReady?.(isReconnect);
                } else if (eventName === 'session.status_changed') {
                  handlers.onSessionStatusChanged?.(parsed as SessionStatusChangedPayload);
                } else if (eventName === 'project.files_changed') {
                  handlers.onProjectFilesChanged?.(parsed as ProjectFilesChangedPayload);
                } else if (eventName === 'memory.changed') {
                  handlers.onMemoryChanged?.();
                } else if (eventName === 'stream/resync_required') {
                  resyncTriggered = true;
                  handlers.onResyncRequired?.();
                }
              }
            }
          } finally {
            if (watchdogTimer !== null) clearTimeout(watchdogTimer);
            try {
              reader.releaseLock();
            } catch {
              // Ignore
            }
          }
        } catch (err) {
          if (disposed || paused || gen !== loopGeneration || localController.signal.aborted) return;
          if (err instanceof DOMException && err.name === 'AbortError') return;
        }

        if (disposed || paused || gen !== loopGeneration || localController.signal.aborted) return;
        attempt += 1;
        const waitMs = resyncTriggered
          ? 800
          : Math.min(BASE_RETRY_MS * 2 ** (attempt - 1), MAX_RETRY_MS);
        try {
          await delay(waitMs, localController.signal);
        } catch {
          return;
        }
      }
    };

    void runLoop();
  };

  const stopOnPageHide = () => {
    if (disposed) return;
    paused = true;
    controller.abort();
  };

  const resumeOnPageShow = (event: PageTransitionEvent) => {
    if (disposed) return;
    if (event.persisted || paused) {
      paused = false;
      hasConnectedOnce = true;
      handlers.onResyncRequired?.();
      startLoop();
    }
  };

  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', stopOnPageHide);
    window.addEventListener('pageshow', resumeOnPageShow);
  }

  startLoop();

  return () => {
    disposed = true;
    paused = true;
    if (typeof window !== 'undefined') {
      window.removeEventListener('pagehide', stopOnPageHide);
      window.removeEventListener('pageshow', resumeOnPageShow);
    }
    controller.abort();
  };
}
