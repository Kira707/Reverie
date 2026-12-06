import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import { MobileBottomSheet } from './MobileBottomSheet';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';
import { ResizableSash } from './ResizableSash';

const MOBILE_MEDIA_QUERY = '(max-width: 767px)';

export function useIsMobile(): boolean {
  const [isMobile, setIsMobile] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.matchMedia(MOBILE_MEDIA_QUERY).matches : false,
  );

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const mq = window.matchMedia(MOBILE_MEDIA_QUERY);
    const onChange = (e: MediaQueryListEvent) => setIsMobile(e.matches);
    setIsMobile(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  return isMobile;
}

interface ThreePaneShellProps {
  leftPane: ReactNode;
  centerPane: ReactNode;
  rightPane: ReactNode;
}

export function ThreePaneShell({ leftPane, centerPane, rightPane }: ThreePaneShellProps) {
  const isMobile = useIsMobile();
  const {
    leftWidth,
    leftOpen,
    rightWidth,
    rightOpen,
    rightFullscreen,
    setLeftWidth,
    resetLeftWidth,
    setLeftOpen,
    setRightWidth,
    resetRightWidth,
    setRightOpen,
    toast,
    clearToast,
  } = useUiStore();

  useEffect(() => {
    if (isMobile) {
      if (useUiStore.getState().leftOpen) {
        useUiStore.getState().setLeftOpen(false);
      }
      if (useUiStore.getState().rightOpen) {
        useUiStore.getState().setRightOpen(false);
      }
    }
  }, [isMobile]);

  const visibleLeftWidth = leftOpen && !rightFullscreen ? `min(${leftWidth}px, 26vw)` : '0px';

  return (
    <div
      data-layout-mode={isMobile ? 'mobile' : 'desktop'}
      className="relative flex h-full w-full overflow-hidden"
      style={{
        backgroundColor: 'var(--bg-canvas)',
        color: 'var(--fg-primary)',
        '--workbench-left-width': visibleLeftWidth,
      } as CSSProperties}
    >
      {/* Desktop Left Sidebar vs Mobile Overlay Drawer */}
      {!isMobile ? (
        <>
          <aside
            data-testid="left-sidebar-pane"
            className="h-full shrink-0 overflow-hidden transition-[width] motion-reduce:transition-none"
            style={{
              width: visibleLeftWidth,
              backgroundColor: 'var(--bg-rail)',
              borderRight:
                leftOpen && !rightFullscreen ? '1px solid var(--border-subtle)' : 'none',
              transitionDuration: 'var(--dur-panel)',
              transitionTimingFunction: 'var(--ease-spring-panel)',
            }}
            aria-hidden={!leftOpen || rightFullscreen}
            inert={!leftOpen || rightFullscreen}
          >
            <div className="flex h-full w-full flex-col">
              {leftPane}
            </div>
          </aside>

          {leftOpen && !rightFullscreen && (
            <ResizableSash
              side="left"
              currentWidth={leftWidth}
              onResize={setLeftWidth}
              onReset={resetLeftWidth}
            />
          )}
        </>
      ) : (
        leftOpen && (
          <AccessibleDialog
            data-testid="mobile-left-drawer"
            className="fixed inset-0 z-40 flex bg-black/40 backdrop-blur-[2px]"
            aria-label="项目与会话导航"
            onClose={() => setLeftOpen(false)}
          >
            <aside
              className="flex h-full w-[276px] max-w-[84vw] flex-col overflow-hidden"
              style={{
                backgroundColor: 'var(--bg-rail)',
                boxShadow: 'var(--shadow-popover)',
              }}
              onClick={(e) => e.stopPropagation()}
            >
              {leftPane}
            </aside>
          </AccessibleDialog>
        )
      )}

      {/* Center Stage (hidden smoothly when Right Sidebar enters fullscreen) */}
      {(!rightFullscreen || isMobile) && (
        <main
          className="relative flex h-full min-w-0 flex-1 flex-col overflow-clip"
          style={{
            backgroundColor: 'var(--bg-canvas)',
            minWidth: isMobile ? undefined : 'clamp(390px, 50vw, 480px)',
          }}
        >
          {centerPane}
        </main>
      )}

      {/* Desktop Right Dynamic Sidebar vs Mobile Bottom Sheet */}
      {!isMobile ? (
        <>
          {rightOpen && !rightFullscreen && (
            <ResizableSash
              side="right"
              currentWidth={rightWidth}
              onResize={setRightWidth}
              onReset={resetRightWidth}
            />
          )}

          <aside
            data-testid="right-sidebar-pane"
            className={`h-full overflow-hidden transition-[width] motion-reduce:transition-none ${
              rightFullscreen && rightOpen ? 'min-w-0 flex-1' : 'min-w-0'
            }`}
            style={{
              width: rightOpen
                ? rightFullscreen
                  ? undefined
                  : `min(${rightWidth}px, max(0px, calc(100% - var(--workbench-left-width) - clamp(390px, 50vw, 480px))))`
                : '0px',
              container: 'workbench-inspector / inline-size',
              backgroundColor: 'var(--bg-surface)',
              borderLeft:
                rightOpen && !rightFullscreen ? '1px solid var(--border-subtle)' : 'none',
              transitionDuration: 'var(--dur-panel)',
              transitionTimingFunction: 'var(--ease-spring-panel)',
            }}
            aria-hidden={!rightOpen}
            inert={!rightOpen}
          >
            <div className="flex h-full w-full flex-col">
              {rightPane}
            </div>
          </aside>
        </>
      ) : (
        <MobileBottomSheet open={rightOpen} onClose={() => setRightOpen(false)}>
          {rightPane}
        </MobileBottomSheet>
      )}

      {/* Soft Floating Toast */}
      {toast && (
        <div
          role="status"
          className="optical-popover fixed bottom-5 right-5 z-50 flex max-w-sm items-center gap-2.5 rounded-[12px] px-3.5 py-2.5 text-[13px]"
        >
          <span
            className="h-2 w-2 shrink-0 rounded-full"
            style={{
              backgroundColor:
                toast.tone === 'error'
                  ? 'var(--accent-coral-solid)'
                  : toast.tone === 'success'
                    ? 'var(--accent-emerald-solid)'
                    : 'var(--accent-cobalt-solid)',
            }}
          />
          <span className="leading-snug" style={{ color: 'var(--fg-primary)' }}>
            {toast.text}
          </span>
          <button
            type="button"
            onClick={clearToast}
            className="ml-1 rounded-md p-0.5 transition-colors hover:bg-[var(--hover-wash)]"
            style={{ color: 'var(--fg-muted)' }}
            aria-label="关闭通知"
          >
            <X size={13} />
          </button>
        </div>
      )}
    </div>
  );
}
