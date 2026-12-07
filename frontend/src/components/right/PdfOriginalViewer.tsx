/// <reference types="vite/client" />

import { useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Maximize, Minus, Plus, ScanLine } from 'lucide-react';
import { getDocument, GlobalWorkerOptions, TextLayer } from 'pdfjs-dist';
import type { PDFDocumentLoadingTask, PDFDocumentProxy, PDFPageProxy, RenderTask } from 'pdfjs-dist';
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import { fetchProjectPdfBlob, isAbortError } from '@/api/client';
import './pdfOriginalViewer.css';

GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

const PAGE_PADDING = 12;
const MAX_BITMAP_PIXELS = 16_000_000;

type Zoom = 'width' | 'page' | number;

function clampPage(page: number, total: number) {
  return Number.isFinite(page) ? Math.min(total, Math.max(1, Math.trunc(page))) : 1;
}

function PdfPage({ pdf, page, zoom, width, height, pixelRatio, onScale }: {
  pdf: PDFDocumentProxy;
  page: number;
  zoom: Zoom;
  width: number;
  height: number;
  pixelRatio: number;
  onScale: (scale: number) => void;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [pageProxy, setPageProxy] = useState<PDFPageProxy | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let active = true;
    void pdf.getPage(page).then(
      (loaded) => { if (active) setPageProxy(loaded); },
      () => { if (active) setError(true); },
    );
    return () => { active = false; };
  }, [pdf, page]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host || !pageProxy || width <= 0 || height <= 0) return;
    const base = pageProxy.getViewport({ scale: 1 });
    const fitWidth = Math.max(1, width - 2 * PAGE_PADDING) / base.width;
    const fitHeight = Math.max(1, height - 2 * PAGE_PADDING) / base.height;
    const scale = zoom === 'page' ? Math.min(fitWidth, fitHeight) : zoom === 'width' ? fitWidth : zoom;
    const viewport = pageProxy.getViewport({ scale });
    const outputScale = Math.min(pixelRatio, Math.sqrt(MAX_BITMAP_PIXELS / (viewport.width * viewport.height)));
    const canvas = window.document.createElement('canvas');
    canvas.dataset.testid = 'pdf-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    canvas.width = Math.max(1, Math.floor(viewport.width * outputScale));
    canvas.height = Math.max(1, Math.floor(viewport.height * outputScale));
    canvas.style.width = viewport.width + 'px';
    canvas.style.height = viewport.height + 'px';

    const text = window.document.createElement('div');
    text.className = 'pdf-text-layer';
    text.dataset.testid = 'pdf-text-layer';
    text.style.setProperty('--scale-factor', String(scale));
    const context = canvas.getContext('2d', { alpha: false });
    if (!context) {
      setError(true);
      return;
    }

    let active = true;
    let renderTask: RenderTask | undefined;
    let textLayer: TextLayer | undefined;
    setError(false);
    onScale(scale);
    host.replaceChildren(canvas, text);
    const paint = async () => {
      try {
        renderTask = pageProxy.render({
          canvasContext: context,
          viewport,
          transform: [canvas.width / viewport.width, 0, 0, canvas.height / viewport.height, 0, 0],
        });
        await renderTask.promise;
      } catch {
        if (active) setError(true);
        return;
      }
      if (!active) return;
      try {
        textLayer = new TextLayer({ textContentSource: pageProxy.streamTextContent(), container: text, viewport });
        await textLayer.render();
      } catch {
        text.replaceChildren();
      }
    };
    void paint();
    return () => {
      active = false;
      renderTask?.cancel();
      textLayer?.cancel();
      host.replaceChildren();
      canvas.width = 0;
      canvas.height = 0;
      pageProxy.cleanup();
    };
  }, [pageProxy, zoom, width, height, pixelRatio, onScale]);

  return (
    <>
      {!pageProxy && !error && <div role="status" className="pdf-reader-status">正在读取第 {page} 页…</div>}
      {error && <div role="status" className="pdf-reader-status">无法显示此页。请翻页，或在新窗口打开原件。</div>}
      <div ref={hostRef} className="pdf-page-surface" hidden={error} />
    </>
  );
}

export default function PdfOriginalViewer({ url, page, pageRequest }: {
  url: string;
  page?: number;
  pageRequest?: number;
}) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [selectedPage, setSelectedPage] = useState(page ?? 1);
  const [pageDraft, setPageDraft] = useState<string | null>(null);
  const [zoom, setZoom] = useState<Zoom>('width');
  const [scale, setScale] = useState(1);
  const [size, setSize] = useState({ width: 0, height: 0, pixelRatio: 1 });
  const viewportRef = useRef<HTMLDivElement>(null);
  const total = pdf?.numPages ?? 0;
  const currentPage = clampPage(selectedPage, Math.max(total, 1));

  useEffect(() => {
    const controller = new AbortController();
    let task: PDFDocumentLoadingTask | undefined;
    async function load() {
      try {
        const blob = await fetchProjectPdfBlob(url, controller.signal);
        const data = await blob.arrayBuffer();
        if (controller.signal.aborted) return;
        task = getDocument({ data, isEvalSupported: false });
        const loaded = await task.promise;
        if (!controller.signal.aborted) setPdf(loaded);
      } catch (error) {
        if (!controller.signal.aborted && !isAbortError(error)) setLoadFailed(true);
      }
    }
    void load();
    return () => {
      controller.abort();
      // The loading task owns both the worker and the loaded document.
      void task?.destroy().catch(() => {});
    };
  }, [url]);

  useEffect(() => {
    if (page === undefined) return;
    setSelectedPage(page);
    setPageDraft(null);
    viewportRef.current?.scrollTo(0, 0);
  }, [page, pageRequest]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const measure = () => {
      const width = viewport.clientWidth;
      const height = viewport.clientHeight;
      const pixelRatio = window.devicePixelRatio || 1;
      setSize((previous) => previous.width === width && previous.height === height && previous.pixelRatio === pixelRatio
        ? previous : { width, height, pixelRatio });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(viewport);
    window.addEventListener('resize', measure);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);

  const goToPage = (target: number) => {
    setSelectedPage(clampPage(target, total));
    setPageDraft(null);
    viewportRef.current?.scrollTo(0, 0);
  };
  const commitPage = () => {
    if (pageDraft === null) return;
    goToPage(/^\d+$/.test(pageDraft.trim()) ? Number(pageDraft) : currentPage);
  };
  const changeZoom = (factor: number) => {
    setZoom(Math.min(Math.max(4, scale), Math.max(Math.min(0.25, scale), scale * factor)));
  };

  return (
    <>
      <div role="toolbar" aria-label="PDF 阅读工具" className="pdf-reader-toolbar">
        <div className="pdf-reader-group" role="group" aria-label="翻页">
          <button type="button" className="pdf-control" data-testid="pdf-prev-page" aria-label="上一页" title="上一页"
            disabled={!pdf || currentPage <= 1} onClick={() => goToPage(currentPage - 1)}>
            <ChevronLeft size={15} aria-hidden="true" />
          </button>
          <input
            className="pdf-page-input"
            data-testid="pdf-page-input"
            aria-label="页码"
            inputMode="numeric"
            disabled={!pdf}
            value={pageDraft ?? (pdf ? String(currentPage) : '')}
            onChange={(event) => setPageDraft(event.currentTarget.value)}
            onBlur={commitPage}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault();
                commitPage();
              } else if (event.key === 'Escape') {
                setPageDraft(null);
              }
            }}
          />
          <span className="pdf-page-total" data-testid="pdf-page-total">/ {total || '—'}</span>
          <button type="button" className="pdf-control" data-testid="pdf-next-page" aria-label="下一页" title="下一页"
            disabled={!pdf || currentPage >= total} onClick={() => goToPage(currentPage + 1)}>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        </div>
        <div className="pdf-reader-group" role="group" aria-label="缩放">
          <button type="button" className="pdf-control" data-testid="pdf-zoom-out" aria-label="缩小" title="缩小"
            disabled={!pdf || scale <= 0.25} onClick={() => changeZoom(1 / 1.2)}>
            <Minus size={14} aria-hidden="true" />
          </button>
          <output className="pdf-zoom-value" data-testid="pdf-zoom-value" aria-label="缩放比例">
            {pdf ? Math.round(scale * 100) + '%' : '—'}
          </output>
          <button type="button" className="pdf-control" data-testid="pdf-zoom-in" aria-label="放大" title="放大"
            disabled={!pdf || scale >= 4} onClick={() => changeZoom(1.2)}>
            <Plus size={14} aria-hidden="true" />
          </button>
          <button type="button" className="pdf-control" data-testid="pdf-fit-width" aria-label="适应宽度" title="适应宽度"
            aria-pressed={zoom === 'width'} disabled={!pdf} onClick={() => setZoom('width')}>
            <ScanLine size={14} aria-hidden="true" />
          </button>
          <button type="button" className="pdf-control" data-testid="pdf-fit-page" aria-label="适应整页" title="适应整页"
            aria-pressed={zoom === 'page'} disabled={!pdf} onClick={() => setZoom('page')}>
            <Maximize size={14} aria-hidden="true" />
          </button>
        </div>
      </div>
      <div ref={viewportRef} className="rev-scroll pdf-reader-viewport" tabIndex={0} role="region" aria-label="PDF 原件页面">
        {pdf ? (
          <div className="pdf-reader-sheet">
            <PdfPage key={currentPage} pdf={pdf} page={currentPage} zoom={zoom} {...size} onScale={setScale} />
          </div>
        ) : (
          <div role="status" className="pdf-reader-status">
            {loadFailed ? '无法加载 PDF 预览。请在新窗口打开或下载原件。' : '正在加载 PDF…'}
          </div>
        )}
      </div>
    </>
  );
}
