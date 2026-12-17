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
      const state = (window.history.state as Record<string, unknown> | null) ?? {};
      window.history.pushState({ ...state, [LAYERS_KEY]: [...layers(), token] }, '', window.location.href);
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
        const list = layers();
        if (list[list.length - 1] === token) window.history.back();
      }, 0);
    };
  }, [active, token]);
}
