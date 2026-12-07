export class FilePreviewRequest {
  private nextId = 0;
  private active: { view: AbortController; transfer: AbortController; scopeKey: string | null } | null = null;

  isCurrent(id: number) {
    return this.nextId === id;
  }

  begin(scopeKey: string | null = null) {
    this.cancel();
    const id = this.nextId;
    const active = {
      view: new AbortController(),
      transfer: new AbortController(),
      scopeKey,
    };
    this.active = active;

    return {
      id,
      signal: active.transfer.signal,
      viewSignal: active.view.signal,
      isCurrent: () => this.isCurrent(id) && !active.view.signal.aborted,
      finish: () => {
        if (this.active === active) this.active = null;
      },
    };
  }

  cancel() {
    this.nextId += 1;
    this.active?.view.abort();
    this.active = null;
  }

  cancelTransfer() {
    this.active?.transfer.abort();
    this.cancel();
  }

  cancelTransferUnless(scopeKey: string) {
    if (this.active && this.active.scopeKey === scopeKey) {
      return false;
    }
    this.cancelTransfer();
    return true;
  }
}
