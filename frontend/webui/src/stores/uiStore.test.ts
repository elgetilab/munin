import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { _resetUiStoreForTests, useUiStore } from './uiStore';

// The saved sidebar is the wide-screen preference; a phone starts with the
// drawer closed whatever was saved.

const setWidth = (w: number) => Object.defineProperty(window, 'innerWidth', { configurable: true, value: w });
const saved = () => JSON.parse(localStorage.getItem('munin-ui') ?? '{}').state ?? {};
const save = (state: object) => localStorage.setItem('munin-ui', JSON.stringify({ state, version: 0 }));

describe('the saved sidebar', () => {
  const width = window.innerWidth;
  beforeEach(() => { localStorage.clear(); _resetUiStoreForTests(); });
  afterEach(() => { setWidth(width); localStorage.clear(); });

  it('opens a wide screen as it was left', async () => {
    setWidth(1440);
    save({ sidebarOpen: false });
    await useUiStore.persist.rehydrate();
    expect(useUiStore.getState().sidebarOpen).toBe(false);
    save({ sidebarOpen: true });
    await useUiStore.persist.rehydrate();
    expect(useUiStore.getState().sidebarOpen).toBe(true);
  });

  it('does not start a phone with the drawer over the chat', async () => {
    setWidth(390);
    save({ sidebarOpen: true });
    await useUiStore.persist.rehydrate();
    expect(useUiStore.getState().sidebarOpen).toBe(false);
    // ...and the wide-screen choice survives the phone visit.
    expect(saved().sidebarOpen).toBe(true);
  });

  it('a drawer opened on a phone is not saved as the wide-screen choice', async () => {
    setWidth(1440);
    save({ sidebarOpen: false });
    await useUiStore.persist.rehydrate();
    setWidth(390);
    useUiStore.getState().setSidebarOpen(true);
    expect(saved().sidebarOpen).toBe(false);
    useUiStore.getState().syncSidebarToWidth(false);
    expect(useUiStore.getState().sidebarOpen).toBe(false);
  });

  it('closes the drawer when the window narrows and brings the sidebar back when it widens', () => {
    setWidth(1440);
    useUiStore.getState().setSidebarOpen(true);
    setWidth(800);
    useUiStore.getState().syncSidebarToWidth(true);
    expect(useUiStore.getState().sidebarOpen).toBe(false);
    setWidth(1440);
    useUiStore.getState().syncSidebarToWidth(false);
    expect(useUiStore.getState().sidebarOpen).toBe(true);
  });
});
