// The document an HTML artifact runs in (docs/agent-track/ARTIFACT-PREVIEW-PLAN.md
// Phase 1). Same model as a widget: an iframe with only allow-scripts, so an
// opaque origin with no cookies, no storage and no reach into the app, and a CSP
// with no network sources. The difference is that the page's code is model text,
// not ours, so the CSP and our runtime go in front of every byte of it.

import { storedUrl } from './base';
import { withoutOwnPapers } from './paperLink';

// No network: no fetch, no external <img>, no beacons, no CSS url() to a server.
// 'unsafe-eval' adds nothing an inline script cannot already do in this frame,
// and Plotly's WebGL traces compile their shaders' glue code with new Function.
export const PREVIEW_CSP = [
  "default-src 'none'",
  "script-src 'unsafe-inline' 'unsafe-eval'",
  "style-src 'unsafe-inline'",
  'img-src data: blob:',
  'font-src data:',
  'media-src data: blob:',
  'worker-src blob:',
  "base-uri 'none'",
  "form-action 'none'",
].join('; ');

// Runs before the page's own scripts and tells the host what the page could not
// do, since a blocked load or a thrown error otherwise just leaves a blank frame.
// A link is handed to the host, which asks before opening it (plan Q5); a
// same-page #anchor still scrolls.
export const PREVIEW_RUNTIME = [
  '(function () {',
  "  function post(m) { try { parent.postMessage(m, '*'); } catch (e) {} }",
  "  document.addEventListener('securitypolicyviolation', function (e) {",
  "    post({ type: 'blocked', url: String(e.blockedURI || ''), directive: String(e.effectiveDirective || '') });",
  '  });',
  "  window.addEventListener('error', function (e) {",
  "    if (e && e.message) post({ type: 'error', message: String(e.message).slice(0, 300) });",
  '  });',
  "  window.addEventListener('unhandledrejection', function (e) {",
  '    var r = e && e.reason;',
  "    post({ type: 'error', message: String(r && r.message || r).slice(0, 300) });",
  '  });',
  "  document.addEventListener('click', function (e) {",
  "    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;",
  '    if (!a) return;',
  "    var href = a.getAttribute('href') || '';",
  "    if (href.charAt(0) === '#') return;",
  '    e.preventDefault();',
  "    post({ type: 'link', href: a.href, written: href });",
  '  }, true);',
  "  document.addEventListener('submit', function (e) { e.preventDefault(); }, true);",
  '})();',
].join('\n');

// A page that sets nothing gets a white page with dark text, as in a browser
// tab: these are pages the model designed, not app chrome, so they do not
// follow the app's theme. Anything the page sets comes later and wins.
const BASE_STYLE = ':root{color-scheme:light;background:#fff;color:#000}';

/** Keeps script text from ending its <script> element or opening an HTML comment. */
export function escapeInlineScript(code: string): string {
  return code.replace(/<\/(script)/gi, '<\\/$1').replace(/<!--/g, '<\\!--');
}

// ── Bundled libraries (plan Q1) ─────────────────────────────────────────────

export type PreviewLibrary = 'chart.js' | 'plotly';

// Kept equal to package.json by htmlPreview.test.ts.
export const BUNDLED_VERSIONS: Record<PreviewLibrary, string> = {
  'chart.js': '4.6.2',
  plotly: '4.3.0',
};

export const LIBRARY_LABELS: Record<PreviewLibrary, string> = {
  'chart.js': 'Chart.js',
  plotly: 'Plotly',
};

// The CDN addresses models use for each. The capture group is the requested
// version, when the URL names one.
const LIBRARY_URLS: Record<PreviewLibrary, RegExp[]> = {
  'chart.js': [
    /^https?:\/\/(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/chart\.js(?:@([^/]+))?(?:\/|$)/i,
    /^https?:\/\/cdnjs\.cloudflare\.com\/ajax\/libs\/Chart\.js\/([^/]+)\//i,
  ],
  plotly: [
    /^https?:\/\/cdn\.plot\.ly\/plotly-(?:basic-|cartesian-|gl2d-|gl3d-|finance-)?(latest|[\d.]+)(?:\.min)?\.js/i,
    /^https?:\/\/(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/plotly\.js(?:-dist(?:-min)?|-basic-dist(?:-min)?)?(?:@([^/]+))?(?:\/|$)/i,
    /^https?:\/\/cdnjs\.cloudflare\.com\/ajax\/libs\/plotly\.js\/([^/]+)\//i,
  ],
};

export interface LibraryUse {
  library: PreviewLibrary;
  /** The version the page asked for, when its URL names one ("latest" counts as none). */
  requested: string | null;
  /** The whole <script ...></script> element, replaced by the bundled copy. */
  tag: string;
}

// An external script element: <script ... src="..." ...></script>, either quote.
const SCRIPT_SRC_TAG = /<script\b[^>]*?\bsrc\s*=\s*(["'])([^"']+)\1[^>]*>\s*<\/script\s*>/gi;

function libraryOf(url: string): { library: PreviewLibrary; requested: string | null } | null {
  for (const library of Object.keys(LIBRARY_URLS) as PreviewLibrary[]) {
    for (const pattern of LIBRARY_URLS[library]) {
      const m = pattern.exec(url.trim());
      if (m) {
        const v = m[1] && m[1] !== 'latest' ? m[1].replace(/^\^|~/, '') : null;
        return { library, requested: v };
      }
    }
  }
  return null;
}

/** The bundled libraries a page loads from a CDN, in the order it loads them. */
export function findLibraries(html: string): LibraryUse[] {
  const uses: LibraryUse[] = [];
  for (const m of html.matchAll(SCRIPT_SRC_TAG)) {
    const found = libraryOf(m[2]);
    if (found) uses.push({ ...found, tag: m[0] });
  }
  return uses;
}

/** "Chart.js 3.9.1 requested, 4.6.2 provided" when the major versions differ. */
export function versionNotes(uses: LibraryUse[]): string[] {
  const notes = new Set<string>();
  for (const use of uses) {
    if (!use.requested) continue;
    const ours = BUNDLED_VERSIONS[use.library];
    const major = (v: string) => v.split('.')[0];
    if (/^\d/.test(use.requested) && major(use.requested) !== major(ours)) {
      notes.add(`${LIBRARY_LABELS[use.library]} ${use.requested} requested, ${ours} provided`);
    }
  }
  return [...notes];
}

const LOADERS: Record<PreviewLibrary, () => Promise<{ default: string }>> = {
  // chart.js's package exports do not list its UMD build, so it is reached by path.
  'chart.js': () => import('../../node_modules/chart.js/dist/chart.umd.min.js?raw'),
  plotly: () => import('plotly.js-dist-min/plotly.min.js?raw'),
};

const loaded = new Map<PreviewLibrary, Promise<string>>();

/** The code of each library, fetched from our own bundle the first time a page uses it. */
export async function loadLibraries(libraries: Iterable<PreviewLibrary>): Promise<Partial<Record<PreviewLibrary, string>>> {
  const wanted = [...new Set(libraries)];
  const codes = await Promise.all(wanted.map(lib => {
    let p = loaded.get(lib);
    if (!p) {
      p = LOADERS[lib]().then(m => m.default);
      p.catch(() => loaded.delete(lib));
      loaded.set(lib, p);
    }
    return p;
  }));
  return Object.fromEntries(wanted.map((lib, i) => [lib, codes[i]]));
}

/**
 * The page as the frame runs it. Our charset, CSP, base style and runtime come
 * first, before any model text: anything the page puts ahead of its own <head>
 * still runs under the policy, and a <meta> policy of its own can only tighten
 * it (policies intersect). Script tags for a bundled library become the
 * bundled code; any other external script stays and is blocked by the policy.
 */
export function buildHtmlPreviewDocument(html: string, libraries: Partial<Record<PreviewLibrary, string>> = {}): string {
  let body = html;
  for (const use of findLibraries(html)) {
    const code = libraries[use.library];
    if (code === undefined) continue;
    // A function replacer: library code is full of `$&` and `$1`.
    body = body.replace(use.tag, () => `<script data-munin-library="${use.library}">${escapeInlineScript(code)}</script>`);
  }
  return [
    '<!doctype html>',
    '<meta charset="utf-8">',
    `<meta http-equiv="Content-Security-Policy" content="${PREVIEW_CSP}">`,
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    `<style>${BASE_STYLE}</style>`,
    `<script>${PREVIEW_RUNTIME}</script>`,
    body,
  ].join('\n');
}

// Messages the runtime sends. The host checks the frame they came from.
export type PreviewMessage =
  | { type: 'blocked'; url: string; directive: string }
  | { type: 'error'; message: string }
  | { type: 'link'; href: string; written?: string };

export function parsePreviewMessage(data: unknown): PreviewMessage | null {
  if (typeof data !== 'object' || data === null) return null;
  const d = data as Record<string, unknown>;
  if (d.type === 'blocked' && typeof d.url === 'string') {
    return { type: 'blocked', url: d.url, directive: typeof d.directive === 'string' ? d.directive : '' };
  }
  if (d.type === 'error' && typeof d.message === 'string') return { type: 'error', message: d.message };
  if (d.type === 'link' && typeof d.href === 'string') {
    return { type: 'link', href: d.href, ...(typeof d.written === 'string' ? { written: d.written } : {}) };
  }
  return null;
}

/**
 * Where a link of a preview leads. The frame reads `/api/...` from the root of the
 * site, which under a host application's path is the host's (lib/base.ts).
 */
export function previewLinkAddress(link: { href: string; written?: string }): string {
  if (!link.written || !/^\s*[/\\]/.test(link.written)) return withoutOwnPapers(link.href);
  try {
    return withoutOwnPapers(new URL(storedUrl(link.written), window.location.href).href);
  } catch {
    return link.href;
  }
}

/** Only web links leave a preview, and only after the user agrees. */
export function openableLink(href: string): string | null {
  try {
    const url = new URL(href);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null;
  } catch {
    return null;
  }
}

/** A blocked address as a short line: host and path, no query string. */
export function describeBlocked(url: string): string {
  if (!url || url === 'inline' || url === 'eval') return url || 'a resource';
  try {
    const u = new URL(url);
    return `${u.host}${u.pathname}`.slice(0, 120);
  } catch {
    return url.slice(0, 120);
  }
}
