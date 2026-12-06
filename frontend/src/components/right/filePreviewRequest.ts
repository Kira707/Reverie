export class FilePreviewRequest {
  private nextId = 0;
  private controller: AbortController | null = null;

  isCurrent(id: number) {
    return this.nextId === id;
  }

  begin() {
    this.cancel();
    const id = this.nextId;
    const controller = new AbortController();
    this.controller = controller;

    return {
      id,
      signal: controller.signal,
      isCurrent: () => this.isCurrent(id) && !controller.signal.aborted,
      finish: () => {
        if (this.controller === controller) this.controller = null;
      },
    };
  }

  cancel() {
    this.nextId += 1;
    this.controller?.abort();
    this.controller = null;
  }
}
