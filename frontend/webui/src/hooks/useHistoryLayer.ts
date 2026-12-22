import { useEffect, useRef, useState } from 'react';

// A history entry for something that covers the page without changing the URL,
// such as the artifact panel on a phone or a preview in full screen, so Back
// closes it instead of leaving the chat (plan Phase 3, item 6).
//
// The entry copies history.state, so lib/nav.ts still reads the same overlay
// entry from it and App's popstate handler sees the same page and does nothing.
// Each layer adds its own token to a list in the state; a layer whose token is
// gone after a popstate was closed by Back.

const LAYERS_KEY = 'muninLayers';

function layers(): string[] {
  const state = window.history.state as Record<string, unknown> | null;
  const list = state?.[LAYERS_KEY];
  return Array.isArray(list) ? list.filter((t): t is string => typeof t === 'string') : [];
}

let counter = 0;
// Effects currently holding each token. StrictMode runs an effect, its cleanup
// and the effect again in a row; the step back waits a tick and is skipped if
// the layer was claimed again, or the popstate it caused would close the layer
// just opened.
const claims = new Map<string, number>();
// Closed layers whose entry something else already stepped over or wrote over,
// so their own step back is called off.
const handled = new Set<string>();

/**
 * For code about to move the history itself (lib/nav.ts, a layer opening): how
 * many layer entries on top of the current one belong to layers that just closed
 * without Back, such as a menu whose item opened Sources or a new chat. The
 * caller steps over them or writes over the top one, and their own step back is
 * called off, so no dead entry is left for Back to land on. With `all`, open
 * layers count too, for a move that closes everything.
 */
export function takeLayerEntries(all = false): number {
  const list = layers();
  let n = 0;
  for (let i = list.length - 1; i >= 0; i--) {
    if (!all && (claims.get(list[i]) ?? 0) > 0) break;
    handled.add(list[i]);
    n++;
  }
  return n;
}

/** Whether a layer that is still open has a token on the current entry. */
export function hasOpenLayer(): boolean {
  return layers().some(t => (claims.get(t) ?? 0) > 0);
}

/**
 * While `active`, keeps an entry in the browser history. Back calls `onBack`,
 * which should close the layer; if it does not (a draft the user keeps), the
 * entry comes back so the next Back asks again. Closing it any other way takes
 * the entry off.
 */
export function useHistoryLayer(active: boolean, onBack: () => void): void {
  const [token] = useState(() => `layer-${Date.now().toString(36)}-${++counter}`);
  const onBackRef = useRef(onBack);
  useEffect(() => { onBackRef.current = onBack; });

  useEffect(() => {
    if (!active) return;
    claims.set(token, (claims.get(token) ?? 0) + 1);
    let live = true;
    const push = () => {
      if (layers().includes(token)) return;
      handled.delete(token);
      // A layer that closed as this one opened (the menu item that opened it)
      // gives up its entry rather than leaving it under this one.
      const closing = takeLayerEntries();
      const kept = layers().slice(0, layers().length - closing);
      const state = (window.history.state as Record<string, unknown> | null) ?? {};
      const next = { ...state, [LAYERS_KEY]: [...kept, token] };
      if (closing > 0) window.history.replaceState(next, '', window.location.href);
      else window.history.pushState(next, '', window.location.href);
    };
    push();
    const onPop = () => {
      if (layers().includes(token)) return;
      onBackRef.current();
      // Still open after onBack: the user kept it, so it needs its entry again.
      setTimeout(() => { if (live) push(); }, 0);
    };
    window.addEventListener('popstate', onPop);
    return () => {
      live = false;
      window.removeEventListener('popstate', onPop);
      claims.set(token, (claims.get(token) ?? 1) - 1);
      // Closed by a button, not by Back: step off our entry if it is on top.
      setTimeout(() => {
        if ((claims.get(token) ?? 0) > 0) return;
        claims.delete(token);
        if (handled.delete(token)) return;
        const list = layers();
        if (list[list.length - 1] === token) window.history.back();
      }, 0);
    };
  }, [active, token]);
}
