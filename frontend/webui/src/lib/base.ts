/**
 * Where the page sits in its site, and the only place that knows.
 *
 * Munin's own site has the page at `/`. A host application shows it under a path,
 * say `/munin/` (docs/adr/0016-embedded-mode.md, D7). There is one build: the server
 * writes the path into two <meta> tags of index.html, and everything below reads
 * them from there.
 *
 * All other code thinks in app addresses, which begin at the page's own root
 * (`/c/<id>`, `/api/chats`). They become browser addresses here, on the way out, and
 * the address bar is read back through here:
 *
 *   appUrl        for a request, a link, an image: an address this code wrote itself
 *   storedUrl     for an address out of a chat or an answer, which anyone may have
 *                 written. Stored text itself is never changed, only what is shown
 *   pushUrl, replaceUrl, appLocation   instead of window.history and window.location
 *
 * src/addresses.test.ts fails when code goes around this.
 */

export interface AppLocation {
  pathname: string;
  search: string;
  hash: string;
}

export interface Addresses {
  /** The path of the page, with a slash at the start and the end. */
  base: string;
  /** True when a host application shows Munin and supplies the login. */
  embedded: boolean;
  appUrl(address: string): string;
  appPath(browserPath: string): string;
  storedUrl(address: string): string;
  isInsideApp(address: string): boolean;
}

// What of a stored address belongs to Munin. Any other path of a shared address is
// the host's, and stays as it is written.
const MUNIN_PATH = /^\/(?:$|(?:api|paper|shared|demo|c|knowledge|compute|jobs)(?:\/|$))/;

/** The path from the <meta> tag, or `/` for anything that is not a plain path. */
export function parseBase(content: string | null | undefined): string {
  const path = content?.trim() ?? '';
  return /^\/(?:[\w.~-]+\/)*$/.test(path) && !/\/\.{1,2}\//.test(path) ? path : '/';
}

/**
 * Whether a proxy that decodes a path before it looks at it could end up somewhere
 * else. The browser has resolved plain `..` already; `..%2f` it leaves alone, and
 * `..;x`, which some servers read as `..` (they drop what follows the semicolon).
 */
function climbs(pathname: string): boolean {
  let path = pathname;
  for (let i = 0; i < 5; i++) {
    if (path.includes('\\') || /(?:^|\/)\.\.(?:;[^/]*)?(?:\/|$)/.test(path)) return true;
    let decoded: string;
    try {
      decoded = decodeURIComponent(path);
    } catch {
      return /%(?:2e|2f|5c|25)/i.test(path);
    }
    if (decoded === path) return false;
    path = decoded;
  }
  return true;
}

/** Everything below for a given path. Separate from the page's own, for tests. */
export function addressesAt(base: string, embedded: boolean): Addresses {
  const root = base.slice(0, -1);
  const inside = (path: string) => {
    const pathname = path.split(/[?#]/, 1)[0];
    return pathname === root || pathname.startsWith(base);
  };

  const appUrl = (address: string) =>
    (!root || !/^\/(?![/\\])/.test(address) || inside(address) ? address : root + address);

  const appPath = (path: string) => (root && inside(path) ? path.slice(root.length) || '/' : path);

  // Read the way the browser reads it, which also settles `..`, backslashes and
  // line breaks. What is returned is built from that, so that the address that was
  // checked is the one that is opened.
  const storedUrl = (address: string) => {
    if (!root) return address;
    let url: URL;
    try {
      url = new URL(address, window.location.href);
    } catch {
      return address;
    }
    if (url.origin !== window.location.origin || !/^https?:$/.test(url.protocol)) return address;
    // eslint-disable-next-line no-control-regex
    if (!/^[\u0000-\u0020]*[/\\]/.test(address)) return url.href;
    const path = url.pathname + url.search + url.hash;
    return MUNIN_PATH.test(url.pathname) && !inside(url.pathname) && !climbs(url.pathname) ? root + path : path;
  };

  const isInsideApp = (address: string) => {
    try {
      const url = new URL(storedUrl(address), window.location.href);
      return url.origin === window.location.origin && /^https?:$/.test(url.protocol)
        && inside(url.pathname) && !(root && climbs(url.pathname));
    } catch {
      return false;
    }
  };

  return { base, embedded, appUrl, appPath, storedUrl, isInsideApp };
}

function meta(name: string): string | null {
  if (typeof document === 'undefined') return null;
  return document.querySelector(`meta[name="${name}"]`)?.getAttribute('content') ?? null;
}

const page = addressesAt(parseBase(meta('munin-base')), meta('munin-embedded') === '1');

export const { base: BASE, embedded: EMBEDDED, appUrl, storedUrl, isInsideApp } = page;

/** The address bar, as the app sees it. */
export function appLocation(): AppLocation {
  const { pathname, search, hash } = window.location;
  return { pathname: page.appPath(pathname), search, hash };
}

/** window.history.pushState with an app address. */
export function pushUrl(state: unknown, address: string): void {
  window.history.pushState(state, '', appUrl(address));
}

/** window.history.replaceState with an app address. */
export function replaceUrl(state: unknown, address: string): void {
  window.history.replaceState(state, '', appUrl(address));
}

// A host may serve the page at /munin as well. The theme cookie is for /munin/, and the
// browser does not show it to a page at /munin.
if (EMBEDDED && window.location.pathname + '/' === BASE) {
  const { pathname, search, hash } = appLocation();
  replaceUrl(window.history.state, pathname + search + hash);
}
