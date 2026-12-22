/**
 * Client-side navigation helpers.
 *
 * Sidebar entries are real `<a href>` elements rather than buttons so the
 * browser can treat them like any other link: ctrl/cmd-click opens a new tab,
 * shift-click a new window, and right-click offers both in the context menu.
 * A plain left click is still handled in-app (preventDefault, then a store
 * update), so ordinary use never reloads the SPA.
 *
 * Every href below is a URL that loads correctly in a fresh tab: Caddy serves
 * the chat app with `try_files {path} /index.html`, and App.tsx resolves
 * `/c/<id>`, `/knowledge` and `?project=` on mount.
 */

/** The click-event fields that decide who handles a click. Structurally
 *  satisfied by both React.MouseEvent and a native MouseEvent. */
interface ClickModifiers {
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  button: number;
}

/**
 * True when the browser, not the app, should handle this click: any modifier
 * key held, or a non-primary mouse button. Call sites return early on true so
 * the anchor's default action (open in new tab / window) survives, and so the
 * current tab does NOT also navigate.
 *
 * Middle clicks arrive as `auxclick` in current browsers and never reach a
 * React onClick handler at all; the `button !== 0` arm covers anything that
 * still dispatches `click` for them.
 */
export function isModifiedClick(e: ClickModifiers): boolean {
  return e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0;
}

/** Canonical path for a saved conversation. Kept byte-identical to the
 *  pushState in App.tsx's conversation-URL effect so the address bar reads
 *  the same whether you clicked the row or opened the link directly. */
export function conversationPath(id: string): string {
  return `/c/${id}`;
}

/** Path that starts a fresh chat. With a project id, the new chat is filed
 *  into that project — App.tsx reads the param on mount and strips it. */
export function newChatPath(projectId?: string | null): string {
  return projectId ? `/?project=${encodeURIComponent(projectId)}` : '/';
}

import { hasOpenLayer, takeLayerEntries } from '../hooks/useHistoryLayer';

// ── Overlays in the browser history ─────────────────────────────────────────
//
// Settings, Admin, Project settings and the phone drawer cover the page without
// changing the URL. Each still gets a history entry, marked in history.state, so
// Back closes it rather than changing the chat behind it or leaving the app.

const OVERLAY_KEY = 'muninOverlay';

export type OverlayView = 'settings' | 'admin' | 'project';

export interface OverlayState<P extends { id: string } = { id: string }> {
  view: OverlayView | null;
  // The project being edited, when view is 'project'.
  project: P | null;
  drawer: boolean;
  // The hash the entry's URL carries ("#api" for a Settings tab, "" for none).
  // Left out, the entry keeps whatever hash the address bar has.
  hash?: string;
}

interface OverlayEntry extends OverlayState {
  // How many history entries above the page these overlays account for.
  depth: number;
}

const NO_OVERLAY: OverlayEntry = { view: null, project: null, drawer: false, depth: 0 };

// The depth of the entry the page was last on, for a popstate to compare with.
let knownDepth = 0;
// Where pushAppPath is going, while history steps down to the entry it reuses.
let pendingPath: string | null = null;
// An overlay entry left under a layer's entry when the overlay closed as the
// layer opened (the drawer under Munin Code). It still says the overlay is open,
// so landing on it steps on down by `steps` instead of reopening the overlay.
let staleEntry: { depth: number; steps: number } | null = null;

/** What the current history entry says is open. */
export function readOverlayEntry(): OverlayEntry {
  return (window.history.state as Record<string, OverlayEntry> | null)?.[OVERLAY_KEY] ?? NO_OVERLAY;
}

function overlayUrl(hashOverride?: string): string {
  const { pathname, search, hash } = window.location;
  return `${pathname}${search}${hashOverride ?? hash}`;
}

/**
 * Makes the history match what is open: an entry for each layer that opened, and
 * Back over an entry for one that closed some other way.
 */
export function syncOverlayHistory(wanted: OverlayState): void {
  if (pendingPath !== null) return;
  const current = readOverlayEntry();
  const sameView = wanted.view === current.view && wanted.project?.id === current.project?.id;
  // Only an overlay entry carries a hash of its own: the page under it keeps a
  // clean URL, so Back never lands on one that names a Settings tab.
  const sameHash = wanted.hash === undefined || !wanted.view || wanted.hash === (current.hash ?? '');
  if (sameView && wanted.drawer === current.drawer && sameHash) return;

  const write = (method: 'pushState' | 'replaceState', depth: number) => {
    window.history[method]({ [OVERLAY_KEY]: { ...wanted, depth } }, '', overlayUrl(wanted.view ? wanted.hash : undefined));
    knownDepth = depth;
  };
  // Entries of history layers (useHistoryLayer) that closed as this changed,
  // such as the menu whose item did it: stepped over, or written over.
  const closedLayers = takeLayerEntries();
  const stepBack = (steps: number) => {
    if (hasOpenLayer()) {
      // A layer opened as this closed (Munin Code from the drawer's menu), and
      // stepping back would take its entry and close it. Its entry says what is
      // open instead; Back from the layer lands on what was open before it.
      const state = (window.history.state as Record<string, unknown> | null) ?? {};
      window.history.replaceState({ ...state, [OVERLAY_KEY]: { ...wanted, depth: current.depth } }, '', overlayUrl(wanted.view ? wanted.hash : undefined));
      knownDepth = current.depth;
      // The entry under it still has the closed overlay open; skipStaleEntry
      // steps over it when the layer closes.
      if (steps > 0) staleEntry = { depth: current.depth, steps };
    } else if (steps + closedLayers > 0) {
      window.history.go(-(steps + closedLayers));
    }
  };

  if (!wanted.view && !wanted.drawer) {
    stepBack(current.depth);
  } else if (current.drawer && !wanted.drawer) {
    // Only the drawer closed: step back to what was under it. Otherwise an item
    // in the drawer opened a view, which takes over the drawer's entry.
    if (sameView) stepBack(1);
    else write('replaceState', current.depth);
  } else if ((wanted.drawer && !current.drawer) || (wanted.view && !current.view)) {
    // Over a closed layer's entry, which is one above the overlay entry it copied.
    write(closedLayers > 0 ? 'replaceState' : 'pushState', current.depth + 1);
  } else {
    write('replaceState', current.depth);
  }
}

/** Overlays do not survive a reload, though history.state does. */
export function dropStaleOverlayEntry(): void {
  staleEntry = null;
  if (readOverlayEntry().depth > 0) window.history.replaceState(null, '', overlayUrl());
  knownDepth = 0;
}

/**
 * Goes to a page within the app. Anything open is closing because of this, so its
 * entry is reused. Back then returns to the page before, not to a closed overlay.
 * With overlays stacked, history first steps down to the lowest of their entries,
 * which takes until the popstate that finishAppPath handles.
 */
export function pushAppPath(path: string): void {
  if (pendingPath !== null) {
    pendingPath = path;
    return;
  }
  staleEntry = null;
  // Layer entries count too: everything open is closing.
  const depth = readOverlayEntry().depth + takeLayerEntries(true);
  if (depth > 1) {
    pendingPath = path;
    window.history.go(-(depth - 1));
  } else if (depth === 1) {
    window.history.replaceState(null, '', path);
  } else {
    window.history.pushState(null, '', path);
  }
  knownDepth = 0;
}

/**
 * For the popstate handler: true if this landed on an overlay entry that closed
 * while a layer above it was open, and history is stepping on down past it.
 */
export function skipStaleEntry(): boolean {
  const stale = staleEntry;
  if (!stale) return false;
  const state = window.history.state as Record<string, unknown> | null;
  // The layer's own entry carries its token; the stale one under it does not.
  const onLayer = Array.isArray(state?.muninLayers) && (state.muninLayers as unknown[]).length > 0;
  if (onLayer || readOverlayEntry().depth !== stale.depth) return false;
  staleEntry = null;
  window.history.go(-stale.steps);
  return true;
}

/** For the popstate handler: true if this was pushAppPath stepping down, now done. */
export function finishAppPath(): boolean {
  if (pendingPath === null) return false;
  window.history.replaceState(null, '', pendingPath);
  pendingPath = null;
  knownDepth = 0;
  return true;
}

/**
 * Puts the open chat's path in the address bar. This is the chat changing, not a
 * move to another page, so an overlay open over it stays, and keeps its entry.
 */
export function syncChatPath(path: string): void {
  if (pendingPath !== null) pendingPath = path;
  else if (readOverlayEntry().depth > 0) {
    // The overlay keeps its own hash (a Settings tab) under the new path.
    window.history.replaceState(window.history.state, '', `${path}${readOverlayEntry().hash ?? ''}`);
  }
  // Over the entry of a layer that closed as the chat changed (a menu's New chat).
  else if (takeLayerEntries() > 0) window.history.replaceState(null, '', path);
  else window.history.pushState(null, '', path);
}

/**
 * For the popstate handler: whether this step only closed an overlay. The page
 * behind it is then unchanged, even if the entry under the overlay still has the
 * path from before the chat got its id. correctChatPath puts that right.
 */
export function popClosedOverlay(): boolean {
  const { depth } = readOverlayEntry();
  const closed = depth < knownDepth;
  knownDepth = depth;
  return closed;
}

export function correctChatPath(path: string): void {
  window.history.replaceState(window.history.state, '', path);
}
