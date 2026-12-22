import { describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { PointerEvent as ReactPointerEvent, MouseEvent as ReactMouseEvent } from 'react';
import { releaseDismisses, useDragToDismiss } from './useDragToDismiss';
import type { DragToDismissOptions } from './useDragToDismiss';

function pointer(x: number, y: number, t: number, extra: Partial<Record<string, unknown>> = {}) {
  return {
    pointerId: 1, isPrimary: true, pointerType: 'touch', button: 0,
    clientX: x, clientY: y, timeStamp: t,
    currentTarget: { setPointerCapture: vi.fn() },
    ...extra,
  } as unknown as ReactPointerEvent<HTMLElement>;
}

function setup(options: Partial<DragToDismissOptions> = {}) {
  const onDismiss = vi.fn();
  const onRelease = vi.fn();
  const hook = renderHook(() => useDragToDismiss({ axis: 'y', direction: 1, onDismiss, onRelease, threshold: 100, ...options }));
  // Drags along y (or x) from 0 to `to` over `ms`, in steps.
  const drag = (to: number, ms: number, steps = 5) => {
    const at = (d: number) => (options.axis === 'x' ? [d, 0] : [0, d]) as [number, number];
    act(() => hook.result.current.bind.onPointerDown(pointer(...at(0), 0)));
    for (let i = 1; i <= steps; i++) {
      act(() => hook.result.current.bind.onPointerMove(pointer(...at((to * i) / steps), (ms * i) / steps)));
    }
  };
  const release = (to: number, ms: number) => {
    const xy = (options.axis === 'x' ? [to, 0] : [0, to]) as [number, number];
    act(() => hook.result.current.bind.onPointerUp(pointer(...xy, ms)));
  };
  return { hook, onDismiss, onRelease, drag, release };
}

describe('releaseDismisses', () => {
  it('closes past the distance, or on a flick toward dismissal', () => {
    expect(releaseDismisses({ distance: 120, velocity: 0 }, 100, 0.5)).toBe(true);
    expect(releaseDismisses({ distance: 20, velocity: 0.8 }, 100, 0.5)).toBe(true);
    expect(releaseDismisses({ distance: 60, velocity: 0.1 }, 100, 0.5)).toBe(false);
    // A fast flick the other way never closes.
    expect(releaseDismisses({ distance: -20, velocity: 0.8 }, 100, 0.5)).toBe(false);
  });
});

describe('useDragToDismiss', () => {
  it('follows the finger and closes when dragged past the threshold', () => {
    const { hook, onDismiss, drag, release } = setup();
    drag(150, 1000);
    expect(hook.result.current.dragging).toBe(true);
    expect(hook.result.current.offset).toBe(150);
    release(150, 1000);
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(hook.result.current.offset).toBe(0);
    expect(hook.result.current.dragging).toBe(false);
  });

  it('closes on a fast flick short of the threshold', () => {
    const { onDismiss, drag, release } = setup();
    drag(60, 60);
    release(60, 60);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it('hands a slow short drag to onRelease instead', () => {
    const { onDismiss, onRelease, drag, release } = setup();
    drag(50, 1000);
    release(50, 1000);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(onRelease).toHaveBeenCalledWith({ distance: 50, velocity: expect.any(Number) });
    expect(onRelease.mock.calls[0][0].velocity).toBeLessThan(0.5);
  });

  it('reports a drag the other way as negative, for a sheet growing to full height', () => {
    const { onDismiss, onRelease, drag, release } = setup();
    drag(-120, 400);
    release(-120, 400);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(onRelease.mock.calls[0][0].distance).toBe(-120);
    expect(onRelease.mock.calls[0][0].velocity).toBeLessThan(0);
  });

  it('closes a drawer dragged to the left', () => {
    const { hook, onDismiss, drag, release } = setup({ axis: 'x', direction: -1 });
    drag(-130, 800);
    expect(hook.result.current.offset).toBe(130);
    release(-130, 800);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it('leaves a press inside the slop as a tap, with its click', () => {
    const { hook, onDismiss, onRelease } = setup();
    act(() => hook.result.current.bind.onPointerDown(pointer(0, 0, 0)));
    act(() => hook.result.current.bind.onPointerMove(pointer(0, 4, 20)));
    expect(hook.result.current.dragging).toBe(false);
    act(() => hook.result.current.bind.onPointerUp(pointer(0, 4, 40)));
    expect(onDismiss).not.toHaveBeenCalled();
    expect(onRelease).not.toHaveBeenCalled();
    const click = { preventDefault: vi.fn(), stopPropagation: vi.fn() } as unknown as ReactMouseEvent<HTMLElement>;
    hook.result.current.bind.onClickCapture(click);
    expect(click.preventDefault).not.toHaveBeenCalled();
  });

  it('swallows the click that ends a drag', () => {
    const { hook, drag, release } = setup();
    drag(50, 1000);
    release(50, 1000);
    const click = { preventDefault: vi.fn(), stopPropagation: vi.fn() } as unknown as ReactMouseEvent<HTMLElement>;
    hook.result.current.bind.onClickCapture(click);
    expect(click.preventDefault).toHaveBeenCalled();
    expect(click.stopPropagation).toHaveBeenCalled();
  });

  it('lets a move across the axis go, so the content still scrolls', () => {
    const { hook, onDismiss, onRelease } = setup({ axis: 'x', direction: -1 });
    act(() => hook.result.current.bind.onPointerDown(pointer(0, 0, 0)));
    act(() => hook.result.current.bind.onPointerMove(pointer(-5, 40, 50)));
    act(() => hook.result.current.bind.onPointerMove(pointer(-200, 60, 100)));
    expect(hook.result.current.dragging).toBe(false);
    act(() => hook.result.current.bind.onPointerUp(pointer(-200, 60, 120)));
    expect(onDismiss).not.toHaveBeenCalled();
    expect(onRelease).not.toHaveBeenCalled();
  });

  it('does nothing while disabled, or for a secondary mouse button', () => {
    const { hook, onDismiss } = setup({ enabled: false });
    act(() => hook.result.current.bind.onPointerDown(pointer(0, 0, 0)));
    act(() => hook.result.current.bind.onPointerMove(pointer(0, 200, 100)));
    expect(hook.result.current.dragging).toBe(false);
    const right = setup();
    act(() => right.hook.result.current.bind.onPointerDown(pointer(0, 0, 0, { pointerType: 'mouse', button: 2 })));
    act(() => right.hook.result.current.bind.onPointerMove(pointer(0, 200, 100)));
    expect(right.hook.result.current.dragging).toBe(false);
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it('a cancelled pointer snaps back without closing', () => {
    const { hook, onDismiss, drag } = setup();
    drag(150, 1000);
    act(() => hook.result.current.bind.onPointerCancel(pointer(0, 150, 1000)));
    expect(hook.result.current.offset).toBe(0);
    expect(onDismiss).not.toHaveBeenCalled();
  });
});
