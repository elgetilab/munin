import { useCallback, useRef, useState } from 'react';
import type { MouseEvent as ReactMouseEvent, PointerEvent as ReactPointerEvent } from 'react';

// Drag a surface away to close it: a bottom sheet down, a drawer to the left.
// Pointer events cover touch, pen and mouse alike. The surface follows the
// finger (the caller renders `offset`); on release it closes past a distance or
// on a fast flick, and otherwise hands the gesture to onRelease (snap back, or
// a sheet growing to full height when dragged the other way).

export interface DragRelease {
  /** Distance travelled toward dismissal, in px (negative: the other way). */
  distance: number;
  /** Speed toward dismissal at release, in px per ms (negative: the other way). */
  velocity: number;
}

export interface DragToDismissOptions {
  /** 'y' for a sheet, 'x' for a drawer. */
  axis: 'x' | 'y';
  /** Which way closes it: 1 is down or right, -1 is up or left. */
  direction: 1 | -1;
  onDismiss: () => void;
  /** Called on a release that did not dismiss. */
  onRelease?: (release: DragRelease) => void;
  enabled?: boolean;
  /** Distance that closes on release, in px, or a function read at release. */
  threshold?: number | (() => number);
  /** A flick toward dismissal at least this fast (px/ms) closes at any distance. */
  flickVelocity?: number;
  /** Movement before a press becomes a drag, so taps and scrolls still work. */
  slop?: number;
}

export interface DragBind {
  onPointerDown: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerMove: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerUp: (e: ReactPointerEvent<HTMLElement>) => void;
  onPointerCancel: (e: ReactPointerEvent<HTMLElement>) => void;
  onClickCapture: (e: ReactMouseEvent<HTMLElement>) => void;
}

export interface DragToDismiss {
  /** Current drag distance toward dismissal (0 when not dragging). */
  offset: number;
  dragging: boolean;
  bind: DragBind;
}

/** Whether a release closes the surface: far enough, or a fast flick its way. */
export function releaseDismisses({ distance, velocity }: DragRelease, threshold: number, flickVelocity: number): boolean {
  return distance >= threshold || (distance > 0 && velocity >= flickVelocity);
}

interface Track {
  id: number;
  startX: number;
  startY: number;
  active: boolean;
  samples: { t: number; d: number }[];
}

// Velocity is read over the last stretch of the gesture, not the whole of it.
const VELOCITY_WINDOW_MS = 100;

export function useDragToDismiss({
  axis,
  direction,
  onDismiss,
  onRelease,
  enabled = true,
  threshold = 80,
  flickVelocity = 0.5,
  slop = 8,
}: DragToDismissOptions): DragToDismiss {
  const [offset, setOffset] = useState(0);
  const [dragging, setDragging] = useState(false);
  const track = useRef<Track | null>(null);
  // A drag ends in a click on whatever the finger started on; swallow that one.
  const suppressClick = useRef(false);

  const along = useCallback((e: { clientX: number; clientY: number }, t: Track) =>
    ((axis === 'x' ? e.clientX - t.startX : e.clientY - t.startY) * direction), [axis, direction]);

  const reset = useCallback(() => {
    track.current = null;
    setDragging(false);
    setOffset(0);
  }, []);

  const onPointerDown = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    if (!enabled || !e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0)) return;
    suppressClick.current = false;
    track.current = { id: e.pointerId, startX: e.clientX, startY: e.clientY, active: false, samples: [{ t: e.timeStamp, d: 0 }] };
  }, [enabled]);

  const onPointerMove = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    const t = track.current;
    if (!t || e.pointerId !== t.id) return;
    const d = along(e, t);
    if (!t.active) {
      const main = Math.abs(axis === 'x' ? e.clientX - t.startX : e.clientY - t.startY);
      const cross = Math.abs(axis === 'x' ? e.clientY - t.startY : e.clientX - t.startX);
      if (Math.max(main, cross) < slop) return;
      // Mostly across the axis: a scroll, not a drag. Let it go.
      if (cross > main) { track.current = null; return; }
      t.active = true;
      setDragging(true);
      try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* pointer already gone */ }
    }
    t.samples.push({ t: e.timeStamp, d });
    const cutoff = e.timeStamp - VELOCITY_WINDOW_MS;
    while (t.samples.length > 2 && t.samples[0].t < cutoff) t.samples.shift();
    setOffset(d);
  }, [along, axis, slop]);

  const onPointerUp = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    const t = track.current;
    if (!t || e.pointerId !== t.id) return;
    if (!t.active) { track.current = null; return; }
    const distance = along(e, t);
    const first = t.samples[0];
    const dt = e.timeStamp - first.t;
    const velocity = dt > 0 ? (distance - first.d) / dt : 0;
    suppressClick.current = true;
    reset();
    const limit = typeof threshold === 'function' ? threshold() : threshold;
    const release = { distance, velocity };
    if (releaseDismisses(release, limit, flickVelocity)) onDismiss();
    else onRelease?.(release);
  }, [along, flickVelocity, onDismiss, onRelease, reset, threshold]);

  const onPointerCancel = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    if (track.current && e.pointerId === track.current.id) reset();
  }, [reset]);

  const onClickCapture = useCallback((e: ReactMouseEvent<HTMLElement>) => {
    if (!suppressClick.current) return;
    suppressClick.current = false;
    e.preventDefault();
    e.stopPropagation();
  }, []);

  return { offset, dragging, bind: { onPointerDown, onPointerMove, onPointerUp, onPointerCancel, onClickCapture } };
}
