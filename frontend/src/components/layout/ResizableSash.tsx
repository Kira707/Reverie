import { useEffect, useRef, useState } from 'react';

interface ResizableSashProps {
  side: 'left' | 'right';
  currentWidth: number;
  onResize: (nextWidth: number) => void;
  onReset: () => void;
}

/**
 * 1px subtle border with a 5px transparent hit area (cursor: col-resize).
 * Illuminates with --mode-accent after 120ms hover or while dragging; double-click resets width.
 */
export function ResizableSash({ side, currentWidth, onResize, onReset }: ResizableSashProps) {
  const [lit, setLit] = useState(false);
  const [dragging, setDragging] = useState(false);
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const startXRef = useRef(0);
  const startWidthRef = useRef(currentWidth);

  useEffect(() => {
    return () => {
      if (hoverTimerRef.current !== null) {
        clearTimeout(hoverTimerRef.current);
      }
    };
  }, []);

  const handlePointerEnter = () => {
    if (hoverTimerRef.current !== null) clearTimeout(hoverTimerRef.current);
    hoverTimerRef.current = setTimeout(() => setLit(true), 120);
  };

  const handlePointerLeave = () => {
    if (hoverTimerRef.current !== null) {
      clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    if (!dragging) setLit(false);
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    startXRef.current = e.clientX;
    startWidthRef.current = currentWidth;
    setDragging(true);
    setLit(true);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    const delta = e.clientX - startXRef.current;
    const nextWidth = side === 'left' ? startWidthRef.current + delta : startWidthRef.current - delta;
    onResize(nextWidth);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    setDragging(false);
    setLit(false);
  };

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={side === 'left' ? '调整左侧栏宽度（双击复位）' : '调整右侧检查器宽度（双击复位）'}
      title="拖拽调整宽度，双击复位默认尺寸"
      onPointerEnter={handlePointerEnter}
      onPointerLeave={handlePointerLeave}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerUp}
      onDoubleClick={onReset}
      className="relative z-20 flex h-full w-0 shrink-0 cursor-col-resize select-none items-stretch justify-center"
    >
      {/* 5px invisible pointer hit zone */}
      <div className="absolute inset-y-0 -left-[2px] w-[5px]" />
      {/* 1px optical hairline */}
      <div
        className="h-full w-px transition-colors"
        style={{
          backgroundColor: lit || dragging ? 'var(--mode-accent)' : 'var(--border-subtle)',
          transitionDuration: 'var(--dur-fast)',
        }}
      />
    </div>
  );
}
