import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { useHistoryLayer } from './useHistoryLayer';

const layers = () => ((window.history.state ?? {}) as { muninLayers?: string[] }).muninLayers ?? [];

describe('useHistoryLayer', () => {
  beforeEach(() => { window.history.replaceState({ muninOverlay: { view: null, depth: 0 } }, '', '/c/abc'); });
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

  it('adds an entry that keeps the URL and the overlay state', () => {
    const push = vi.spyOn(window.history, 'pushState');
    renderHook(() => useHistoryLayer(true, () => {}));
    expect(push).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe('/c/abc');
    expect(layers()).toHaveLength(1);
    expect((window.history.state as { muninOverlay: unknown }).muninOverlay).toEqual({ view: null, depth: 0 });
  });

  it('calls onBack when Back takes its entry away', () => {
    const onBack = vi.fn();
    renderHook(() => useHistoryLayer(true, onBack));
    act(() => {
      window.history.replaceState({ muninOverlay: { view: null, depth: 0 } }, '', '/c/abc');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('puts the entry back when the layer stays open after Back', () => {
    vi.useFakeTimers();
    const { rerender } = renderHook(({ on }) => useHistoryLayer(on, () => { /* user kept a draft */ }), { initialProps: { on: true } });
    act(() => {
      window.history.replaceState({}, '', '/c/abc');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    act(() => { vi.runAllTimers(); });
    expect(layers()).toHaveLength(1);
    rerender({ on: true });
  });

  it('steps back off its own entry when closed by a button', () => {
    vi.useFakeTimers();
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const { rerender } = renderHook(({ on }) => useHistoryLayer(on, () => {}), { initialProps: { on: true } });
    rerender({ on: false });
    act(() => { vi.runAllTimers(); });
    expect(back).toHaveBeenCalledTimes(1);
  });

  it('leaves history alone when another entry is on top', () => {
    vi.useFakeTimers();
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const { rerender } = renderHook(({ on }) => useHistoryLayer(on, () => {}), { initialProps: { on: true } });
    window.history.pushState(null, '', '/c/other');
    rerender({ on: false });
    act(() => { vi.runAllTimers(); });
    expect(back).not.toHaveBeenCalled();
  });

  it('survives StrictMode running its effect twice', () => {
    vi.useFakeTimers();
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const push = vi.spyOn(window.history, 'pushState');
    const onBack = vi.fn();
    renderHook(() => useHistoryLayer(true, onBack), { wrapper: StrictMode });
    act(() => { vi.runAllTimers(); });
    expect(back).not.toHaveBeenCalled();
    expect(push).toHaveBeenCalledTimes(1);
    expect(layers()).toHaveLength(1);
    expect(onBack).not.toHaveBeenCalled();
  });
});
