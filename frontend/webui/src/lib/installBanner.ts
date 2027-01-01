// When the "Install Munin" banner may show. Not on a first visit: only once the
// user has had a finished reply, and then from a later visit on (web.dev,
// "Promote install": do not prompt on first load). A visit is a browser session,
// so a reload is the same visit and a new tab or a fresh launch is a later one.

import { HAS } from './installation';

const FIRST_REPLY_KEY = 'munin_pwa_first_reply_visit';
const VISIT_KEY = 'munin_pwa_visit';

function storageGet(store: Storage | undefined, key: string): string | null {
  try { return store?.getItem(key) ?? null; } catch { return null; }
}

function storageSet(store: Storage | undefined, key: string, value: string) {
  try { store?.setItem(key, value); } catch { /* private mode: no banner */ }
}

/** This visit's id, made once per browser session. */
export function currentVisit(): string {
  const existing = storageGet(globalThis.sessionStorage, VISIT_KEY);
  if (existing) return existing;
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  storageSet(globalThis.sessionStorage, VISIT_KEY, id);
  return id;
}

/** Remember the visit of the first finished reply; later replies change nothing. */
export function noteFinishedReply(): void {
  if (storageGet(globalThis.localStorage, FIRST_REPLY_KEY)) return;
  storageSet(globalThis.localStorage, FIRST_REPLY_KEY, currentVisit());
}

/** True from the visit after the one with the first finished reply. Never in a host: it is the host's app. */
export function installBannerEligible(): boolean {
  if (!HAS.installable) return false;
  const firstReplyVisit = storageGet(globalThis.localStorage, FIRST_REPLY_KEY);
  return !!firstReplyVisit && firstReplyVisit !== currentVisit();
}
