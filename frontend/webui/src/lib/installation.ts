/**
 * What this installation has, and the only place that decides it. HAS is known as the
 * page loads. Which packs are on (docs/adr/0015-packs.md) the server says, see below.
 *
 * In a host application (docs/adr/0016-embedded-mode.md, D7) the login, the accounts
 * and the site around the page are the host's. Components ask HAS for the thing they
 * show, not for the mode. The gateway refuses each of these as well.
 */
import { useSyncExternalStore } from 'react';
import { appUrl, EMBEDDED } from './base';

export function installationOf(embedded: boolean) {
  const own = !embedded;
  return {
    /** Munin's other pages: Home, Search, Docs, Upload and the Cite page. */
    siteLinks: own,
    /** Accounts people and admins can change: the login page, sign-out, name, picture,
     *  sign-in addresses, users and groups. Without them, they come from the host. */
    ownAccounts: own,
    /** API keys, their limits, and Munin Code, which works with one. */
    apiKeys: own,
    /** The support button and form. */
    support: own,
    /** An app of its own: service worker, manifest, install banner. */
    installable: own,
  };
}

export const HAS = installationOf(EMBEDDED);

// ── Packs ──

export interface Packs {
  /** The shared collection of papers: the Knowledge page, the Sources panel, `#`
   *  scopes, paper files, and the site's pages to search papers and to upload them. */
  corpus: boolean;
  /** Any tool for papers, in a collection or outside. Texts promise papers only then. */
  literature: boolean;
}

/** From the `packs` of /api/system. Null while nothing is known: then all is there. */
export function packsOf(names: readonly string[] | null): Packs {
  const on = (name: string) => names === null || names.includes(name);
  return { corpus: on('corpus'), literature: on('corpus') || on('science') };
}

/** How long requests wait for the answer, once in a page. Short, because with the corpus
 *  the wait only holds up the Sources button and the Knowledge page. */
export const PACKS_WAIT_MS = 1000;

/** When the page asks again by itself after no answer. Together more than the 60 s for
 *  which the gateway can go on with saved facts that name no packs. */
export const PACKS_RETRY_MS = [2000, 5000, 10_000, 20_000, 40_000];

let packs = packsOf(null);
let answered = false;
let waitedOut = false;
let asking: Promise<void> | null = null;
let retries = 0;
let retry: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<() => void>();

// With both packs the answer changes nothing, and then nothing is drawn again.
function learn(next: Packs): void {
  if (next.corpus === packs.corpus && next.literature === packs.literature) return;
  packs = next;
  listeners.forEach(fn => fn());
}

async function ask(): Promise<void> {
  try {
    // Plain fetch: the address is public, so its failure says nothing about the session.
    // No cached answer: one from while the server was starting names no packs.
    const res = await fetch(appUrl('/api/system'), { cache: 'no-cache' });
    const facts = res.ok ? await res.json() as { packs?: unknown; available?: unknown; stale?: unknown } : null;
    if (!facts || typeof facts !== 'object') return;
    const names = Array.isArray(facts.packs) ? facts.packs.filter(n => typeof n === 'string') : null;
    // No list: a server from before there were packs, which is an answer. Or a gateway
    // that does not reach its backend, and has nothing or only facts it saved earlier.
    if (names === null && (facts.available === false || facts.stale === true)) return;
    answered = true;
    learn(packsOf(names));
  } catch { /* not reachable: nothing is known */ }
}

function askOnce(): Promise<void> {
  clearTimeout(retry);
  asking ??= ask().finally(() => {
    asking = null;
    if (!answered && retries < PACKS_RETRY_MS.length) {
      retry = setTimeout(() => { retries++; void askOnce(); }, PACKS_RETRY_MS[retries]);
    }
  });
  return asking;
}

/** What is known now, for code outside a component. */
export function currentPacks(): Packs {
  return packs;
}

/**
 * The packs once the server has named them. For a request to an address of a pack, which
 * answers `pack_off` without it. Asks again after a failure. After PACKS_WAIT_MS it goes on
 * without the answer, which still counts when it comes.
 */
export async function knownPacks(): Promise<Packs> {
  if (!answered) {
    const answer = askOnce();
    if (waitedOut) return packs;
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([answer, new Promise<void>(resolve => {
      timer = setTimeout(() => { waitedOut = true; resolve(); }, PACKS_WAIT_MS);
    })]);
    clearTimeout(timer);
  }
  return packs;
}

/** The packs for a component. What belongs to a missing one goes when the answer is there. */
export function usePacks(): Packs {
  return useSyncExternalStore(subscribe, currentPacks);
}

function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  return () => { listeners.delete(onChange); };
}

/** For tests: as the server had named these, or nothing yet. */
export function _setPacksForTests(names: readonly string[] | null): void {
  answered = names !== null;
  waitedOut = false;
  asking = null;
  retries = 0;
  clearTimeout(retry);
  learn(packsOf(names));
}
