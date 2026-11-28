import { useEffect, useState, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { useUiStore } from '@/stores/uiStore';
import { MobileBottomSheet } from './MobileBottomSheet';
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
    setLeftWidth,
    resetLeftWidth,
    toggleLeft,
    setRightWidth,
    resetRightWidth,
    setRightOpen,
    toast,
    clearToast,
  } = useUiStore();

  // Auto-collapse side panes when entering < 768px mobile layout so chat stays full-screen
  useEffect(() => {
    if (isMobile) {
      if (useUiStore.getState().leftOpen) {
        useUiStore.getState().toggleLeft();
      }
      if (useUiStore.getState().rightOpen) {
        useUiStore.getState().setRightOpen(false);
      }
    }
  }, [isMobile]);

  return (
    <div
      data-layout-mode={isMobile ? 'mobile' : 'desktop'}
      className="relative flex h-full w-full overflow-hidden"
      style={{ backgroundColor: 'var(--bg-tonal-2)', color: 'var(--fg-primary)' }}
    >
      {/* Desktop Left Rail vs Mobile Overlay Drawer */}
      {!isMobile ? (
        <>
          <aside
            className="h-full shrink-0 overflow-hidden transition-[width,opacity]"
            style={{
              width: leftOpen ? `${leftWidth}px` : '0px',
              opacity: leftOpen ? 1 : 0,
              backgroundColor: 'var(--bg-tonal-1)',
              transitionDuration: 'var(--dur-panel)',
              transitionTimingFunction: 'var(--ease-spring-panel)',
            }}
            aria-hidden={!leftOpen}
          >
            <div className="flex h-full flex-col" style={{ width: `${leftWidth}px` }}>
              {leftPane}
            </div>
          </aside>

          {leftOpen && (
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
          <div
            data-testid="mobile-left-drawer"
            className="fixed inset-0 z-40 flex bg-black/55"
            onClick={toggleLeft}
          >
            <aside
              className="flex h-full w-[280px] max-w-[84vw] flex-col overflow-hidden"
              style={{
                backgroundColor: 'var(--bg-tonal-1)',
                borderRight: '1px solid var(--border-strong)',
                boxShadow: 'var(--shadow-popover)',
              }}
              onClick={(e) => e.stopPropagation()}
            >
              {leftPane}
            </aside>
          </div>
        )
      )}

      {/* Center Stage: Conversation & Autonomous Execution Canvas */}
      <main
        className="relative flex h-full min-w-0 flex-1 flex-col overflow-hidden"
        style={{ backgroundColor: 'var(--bg-tonal-2)' }}
      >
        {centerPane}
      </main>

      {/* Desktop Right Inspector vs Mobile Bottom Sheet (55vh / 90vh) */}
      {!isMobile ? (
        <>
          {rightOpen && (
            <ResizableSash
              side="right"
              currentWidth={rightWidth}
              onResize={setRightWidth}
              onReset={resetRightWidth}
            />
          )}

          <aside
            className="h-full shrink-0 overflow-hidden transition-[width,opacity]"
            style={{
              width: rightOpen ? `${rightWidth}px` : '0px',
              opacity: rightOpen ? 1 : 0,
              backgroundColor: 'var(--bg-tonal-1)',
              transitionDuration: 'var(--dur-panel)',
              transitionTimingFunction: 'var(--ease-spring-panel)',
            }}
            aria-hidden={!rightOpen}
          >
            <div className="flex h-full flex-col" style={{ width: `${rightWidth}px` }}>
              {rightPane}
            </div>
          </aside>
        </>
      ) : (
        <MobileBottomSheet open={rightOpen} onClose={() => setRightOpen(false)}>
          {rightPane}
        </MobileBottomSheet>
      )}

      {/* Lightweight Toast Overlay */}
      {toast && (
        <div
          role="status"
          className="optical-popover fixed bottom-5 right-5 z-50 flex max-w-sm items-center gap-2.5 rounded-[10px] px-3.5 py-2.5 text-[12.5px]"
          style={{
            borderColor:
              toast.tone === 'error'
                ? 'var(--accent-coral-border)'
                : toast.tone === 'success'
                  ? 'var(--accent-emerald-border)'
                  : 'var(--border-strong)',
          }}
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
            className="ml-1 rounded p-0.5 transition-colors hover:bg-[var(--hover-wash)]"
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
