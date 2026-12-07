import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchProjectPdfBlob, getSessionStatusApi, isAbortError, previewProjectFileApi, waitForRequest } from '@/api/client';
import { FilePreviewRequest } from './filePreviewRequest';

describe('workspace preview requests', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('passes and aborts the fetch signal on an explicit tab change', async () => {
    const observed: AbortSignal[] = [];
    const fetch = vi.fn((_url: string, options: RequestInit) => new Promise<Response>((_, reject) => {
      const signal = options.signal!;
      signal.addEventListener('abort', () => {
        observed.push(signal);
        reject(signal.reason);
      }, { once: true });
    }));
    vi.stubGlobal('fetch', fetch);
    const requests = new FilePreviewRequest();
    const original = requests.begin();
    const originalResult = previewProjectFileApi('one', 'A.md', false, undefined, original.signal).catch(isAbortError);
    requests.cancelTransfer();
    const switched = requests.begin();
    const switchedResult = previewProjectFileApi('two', 'B.md', false, undefined, switched.signal).catch(isAbortError);
    expect(original.isCurrent()).toBe(false);
    expect(switched.id).toBeGreaterThan(original.id);
    original.finish();
    expect(switched.isCurrent()).toBe(true);
    requests.cancelTransfer();
    expect(switched.signal.aborted).toBe(true);
    await expect(Promise.all([originalResult, switchedResult])).resolves.toEqual([true, true]);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls.map(([, options]) => options.signal)).toEqual([original.signal, switched.signal]);
    expect(observed).toEqual([original.signal, switched.signal]);
  });

  it('cancels an obsolete view while letting the superseded refresh finish', async () => {
    let finish!: (response: Response) => void;
    const fetch = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; }));
    vi.stubGlobal('fetch', fetch);
    const requests = new FilePreviewRequest();
    const refresh = requests.begin();
    const result = waitForRequest(
      previewProjectFileApi('project', 'first.md', false, undefined, refresh.signal), refresh.viewSignal,
    ).catch(isAbortError);
    const next = requests.begin();
    await expect(result).resolves.toBe(true);
    expect(refresh.signal.aborted).toBe(false);
    expect(refresh.isCurrent()).toBe(false);
    finish(Response.json({ content: 'Late refresh' }));
    refresh.finish();
    expect(next.isCurrent()).toBe(true);
    requests.cancel();
    expect(next.viewSignal.aborted).toBe(true);
  });

  it('loads PDF bytes as a cancellable fetch for local rendering', async () => {
    const controller = new AbortController();
    const fetch = vi.fn().mockResolvedValue(new Response('%PDF-1.7', {
      headers: { 'Content-Type': 'application/pdf' },
    }));
    vi.stubGlobal('fetch', fetch);
    const url = '/api/projects/project/files/raw?path=report.pdf';
    const document = await fetchProjectPdfBlob(url, controller.signal);
    expect(fetch).toHaveBeenCalledWith(url, { credentials: 'same-origin', signal: controller.signal });
    expect(document.type).toBe('application/pdf');
    await expect(document.text()).resolves.toBe('%PDF-1.7');
  });

  it('uses the status snapshot endpoint when a session selection supplies a signal', async () => {
    const status = { status: 'idle', context: { limit_tokens: 1000 } };
    const fetch = vi.fn().mockResolvedValue(Response.json(status));
    vi.stubGlobal('fetch', fetch);
    await expect(getSessionStatusApi('session', new AbortController().signal)).resolves.toEqual(status);
    expect(fetch).toHaveBeenCalledWith('/api/sessions/session/status', expect.any(Object));
  });

  it('aborts an in-flight preview when a shared workbench citation click opens another file', async () => {
    const aborted: string[] = [];
    const fetch = vi.fn((url: string, options: RequestInit) => new Promise<Response>((_, reject) => {
      options.signal!.addEventListener('abort', () => {
        aborted.push(url);
        reject(options.signal!.reason);
      }, { once: true });
    }));
    vi.stubGlobal('fetch', fetch);
    const shared = new FilePreviewRequest();
    const current = shared.begin();
    const pending = previewProjectFileApi('proj', 'old.py', false, undefined, current.signal).catch(isAbortError);

    // Simulates WorkbenchPage.handleOpenFilePreview cancelling the active transfer before openFileTab()
    shared.cancelTransfer();
    await expect(pending).resolves.toBe(true);
    expect(current.signal.aborted).toBe(true);
    expect(aborted).toEqual(['/api/projects/proj/files/preview?path=old.py']);
  });
});
