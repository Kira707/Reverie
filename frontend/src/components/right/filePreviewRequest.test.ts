import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchProjectPdfBlob, getSessionStatusApi, isAbortError, previewProjectFileApi } from '@/api/client';
import { FilePreviewRequest } from './filePreviewRequest';

describe('workspace preview requests', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('aborts the previous file on tab changes and the current one on pane cleanup', async () => {
    const deliver: Array<(response: Response) => void> = [];
    const fetch = vi.fn(() => new Promise<Response>((resolve) => {
      deliver.push(resolve);
    }));
    vi.stubGlobal('fetch', fetch);
    const requests = new FilePreviewRequest();
    const original = requests.begin();
    const originalResult = previewProjectFileApi('one', 'A.md', false, undefined, original.signal).catch(isAbortError);
    const switched = requests.begin();
    const switchedResult = previewProjectFileApi('two', 'B.md', false, undefined, switched.signal).catch(isAbortError);
    expect(original.isCurrent()).toBe(false);
    expect(switched.id).toBeGreaterThan(original.id);
    original.finish();
    expect(switched.isCurrent()).toBe(true);
    requests.cancel();
    expect(switched.signal.aborted).toBe(true);
    await expect(Promise.all([originalResult, switchedResult])).resolves.toEqual([true, true]);
    expect(fetch).toHaveBeenCalledTimes(2);
    deliver.forEach((fulfill) => fulfill(Response.json({ content: 'Late snapshot' })));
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
});
