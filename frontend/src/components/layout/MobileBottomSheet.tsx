import { useRef, useState, type ReactNode } from 'react';
import { Maximize2, Minimize2, X } from 'lucide-react';
import { AccessibleDialog } from '@/components/common/AccessibleDialog';

export type BottomSheetSnap = 'half' | 'full';

interface MobileBottomSheetProps {
  open: boolean;
  onClose: () => void;
  children: ReactNode;
}

/**
 * Draggable Mobile Bottom Sheet (< 768px) with two snap detents: 55vh (half) & 90vh (full) (§3.1).
 */
export function MobileBottomSheet({ open, onClose, children }: MobileBottomSheetProps) {
  const [snap, setSnap] = useState<BottomSheetSnap>('half');
  const [dragDeltaY, setDragDeltaY] = useState(0);
  const [dragging, setDragging] = useState(false);
  const startYRef = useRef(0);

  if (!open) return null;

  const baseVh = snap === 'full' ? 90 : 55;
  const computedHeight = dragging
    ? `clamp(28vh, calc(${baseVh}vh - ${dragDeltaY}px), 94vh)`
    : `${baseVh}vh`;

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('button')) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    startYRef.current = e.clientY;
    setDragDeltaY(0);
    setDragging(true);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    setDragDeltaY(e.clientY - startYRef.current);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    const delta = e.clientY - startYRef.current;
    setDragging(false);
    setDragDeltaY(0);

    if (delta < -60) {
      setSnap('full');
    } else if (delta > 110 && snap === 'half') {
      onClose();
    } else if (delta > 60 && snap === 'full') {
      setSnap('half');
    }
  };

  return (
    <AccessibleDialog
      data-testid="mobile-bottom-sheet"
      data-snap={snap}
      className="fixed inset-0 z-50 flex flex-col justify-end bg-black/55"
      aria-label="工作区检查器"
      onClose={onClose}
    >
      <div
        className={`flex w-full flex-col overflow-hidden rounded-t-[16px] ${
          dragging ? '' : 'transition-[height]'
        }`}
        style={{
          height: computedHeight,
          backgroundColor: 'var(--bg-tonal-1)',
          borderTop: '1px solid var(--border-strong)',
          boxShadow: 'var(--shadow-popover)',
          transitionDuration: 'var(--dur-panel)',
          transitionTimingFunction: 'var(--ease-spring-panel)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drag Handle Header */}
        <div
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          className="flex h-[34px] shrink-0 cursor-ns-resize touch-none select-none items-center justify-between px-3"
          style={{ borderBottom: '1px solid var(--border-subtle)' }}
        >
          <span className="font-mono text-[10.5px]" style={{ color: 'var(--fg-muted)' }}>
            {snap === 'full' ? '90vh' : '55vh'}
          </span>

          <div
            className="h-1 w-10 rounded-full"
            style={{ backgroundColor: 'var(--border-strong)' }}
          />

          <div className="flex items-center gap-1" onPointerDown={(e) => e.stopPropagation()}>
            <button
              type="button"
              data-testid="sheet-snap-toggle"
              onClick={() => setSnap((s) => (s === 'half' ? 'full' : 'half'))}
              className="grid size-6 place-items-center rounded hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
              aria-label={snap === 'half' ? '展开至 90vh 全屏' : '收缩至 55vh 半屏'}
            >
              {snap === 'half' ? <Maximize2 size={12} /> : <Minimize2 size={12} />}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="grid size-6 place-items-center rounded hover:bg-[var(--hover-wash)]"
              style={{ color: 'var(--fg-muted)' }}
              aria-label="关闭底部抽屉"
            >
              <X size={13} />
            </button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-hidden">{children}</div>
      </div>
    </AccessibleDialog>
  );
}
