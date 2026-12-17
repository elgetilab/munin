import { useEffect, useRef, useState, type ReactNode } from 'react';
import { IDENTITY, MAX_SCALE, MIN_SCALE, zoomAt, type View } from '../lib/panZoom';

// Pan and zoom for a figure in the artifact panel (plan Phase 3): the wheel
// zooms at the cursor, a drag pans, two fingers pinch, a double click or
// double tap resets, and the buttons do the same for keyboard users. The page
// under it does not zoom or scroll while a finger is on the figure.

const STEP = 1.5;
const DOUBLE_TAP_MS = 300;
const TAP_SLOP = 10;

interface PanZoomProps {
  children: ReactNode;
  label: string;
  className?: string;
}

export function PanZoom({ children, label, className = '' }: PanZoomProps) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>(IDENTITY);
  const viewRef = useRef(view);
  useEffect(() => { viewRef.current = view; }, [view]);

  // React's onWheel is passive, so it cannot keep the panel from scrolling.
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = box.getBoundingClientRect();
      // A trackpad pinch arrives as a wheel with ctrlKey and small deltas.
      const factor = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015));
      setView(v => zoomAt(v, factor, e.clientX - r.left, e.clientY - r.top));
    };
    box.addEventListener('wheel', onWheel, { passive: false });
    return () => box.removeEventListener('wheel', onWheel);
  }, []);

  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const gesture = useRef<{ view: View; dist: number; mid: { x: number; y: number }; start: { x: number; y: number } } | null>(null);
  const lastTap = useRef<{ t: number; x: number; y: number } | null>(null);
  const moved = useRef(false);

  const local = (e: { clientX: number; clientY: number }) => {
    const r = boxRef.current!.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  };

  const startGesture = () => {
    const pts = [...pointers.current.values()];
    const mid = pts.length > 1
      ? { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 }
      : pts[0];
    const dist = pts.length > 1 ? Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) : 0;
    gesture.current = { view: viewRef.current, dist, mid, start: pts[0] };
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    pointers.current.set(e.pointerId, local(e));
    if (pointers.current.size === 1) moved.current = false;
    startGesture();
  };

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!pointers.current.has(e.pointerId) || !gesture.current) return;
    pointers.current.set(e.pointerId, local(e));
    const pts = [...pointers.current.values()];
    const g = gesture.current;
    if (pts.length > 1 && g.dist > 0) {
      moved.current = true;
      const mid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
      const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
      const zoomed = zoomAt(g.view, dist / g.dist, g.mid.x, g.mid.y);
      setView(zoomed.scale === 1 ? IDENTITY : { ...zoomed, x: zoomed.x + mid.x - g.mid.x, y: zoomed.y + mid.y - g.mid.y });
    } else if (pts.length === 1) {
      const dx = pts[0].x - g.start.x;
      const dy = pts[0].y - g.start.y;
      if (Math.hypot(dx, dy) > TAP_SLOP) moved.current = true;
      // At 1x there is nothing to pan to.
      if (g.view.scale > 1) setView({ ...g.view, x: g.view.x + dx, y: g.view.y + dy });
    }
  };

  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!pointers.current.has(e.pointerId)) return;
    const at = pointers.current.get(e.pointerId)!;
    pointers.current.delete(e.pointerId);
    if (pointers.current.size > 0) {
      startGesture();
      return;
    }
    gesture.current = null;
    if (moved.current) {
      lastTap.current = null;
      return;
    }
    // A double tap, or a double click, puts the figure back.
    const now = e.timeStamp;
    const prev = lastTap.current;
    if (prev && now - prev.t < DOUBLE_TAP_MS && Math.hypot(at.x - prev.x, at.y - prev.y) < TAP_SLOP * 3) {
      setView(IDENTITY);
      lastTap.current = null;
    } else {
      lastTap.current = { t: now, ...at };
    }
  };

  const zoomCentre = (factor: number) => {
    const r = boxRef.current?.getBoundingClientRect();
    setView(v => zoomAt(v, factor, (r?.width ?? 0) / 2, (r?.height ?? 0) / 2));
  };

  const btn = 'w-8 h-8 flex items-center justify-center rounded bg-bg-secondary/90 border border-border text-text-secondary hover:text-text-primary cursor-pointer disabled:opacity-40';

  return (
    <div className={`relative ${className}`}>
      <div
        ref={boxRef}
        data-testid="pan-zoom"
        data-scale={view.scale.toFixed(2)}
        role="group"
        aria-label={`${label}, zoomable`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        className={`overflow-hidden touch-none select-none ${view.scale > 1 ? 'cursor-grab active:cursor-grabbing' : ''}`}
      >
        <div
          style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`, transformOrigin: '0 0' }}
          className="[&_img]:pointer-events-none [&_img]:select-none"
        >
          {children}
        </div>
      </div>
      <div className="absolute top-2 right-2 flex gap-1">
        <button type="button" aria-label="Zoom in" title="Zoom in" onClick={() => zoomCentre(STEP)} disabled={view.scale >= MAX_SCALE} className={btn}>+</button>
        <button type="button" aria-label="Zoom out" title="Zoom out" onClick={() => zoomCentre(1 / STEP)} disabled={view.scale <= MIN_SCALE} className={btn}>-</button>
        <button type="button" aria-label="Reset zoom" title="Reset zoom" onClick={() => setView(IDENTITY)} disabled={view.scale === 1} className={btn}>
          <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /></svg>
        </button>
      </div>
    </div>
  );
}
