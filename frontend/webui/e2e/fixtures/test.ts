import { test as base, expect } from '@playwright/test';

/**
 * What the gateway refuses in a host application (frontend/gateway/host_page.py,
 * and not_in_embedded_mode in its routes), by method and path. The page may not ask
 * for any of it.
 */
export function refusedInHost(method: string, path: string): boolean {
  return (/^\/auth\//.test(path) && !(path === '/auth/me' && method === 'GET'))
    || /^\/(admin|login|logout|verify|search|docs|upload|cite|v1|munin-code)(\/|$)/.test(path)
    || /^\/api\/(keys|munin-code)(\/|$)/.test(path)
    || /^\/api\/admin\/api-access(\/|$)/.test(path)
    || /^\/(sw\.js|manifest\.json|shared\/support-widget\.js)$/.test(path);
}

/**
 * Playwright's `test`, for a page that may sit under a host application's path. A
 * project sets `appBase` (playwright.config.ts). The specs are the same for both and
 * write app addresses: `page.goto('/c/x')` opens /munin/c/x in the second.
 *
 * Under a path the page has to stay there, and may ask only for what there is
 * (refusedInHost). Any request to this server, or to another
 * service of Munin's, and any address in the bar outside the path fails the test. So
 * does a link, image or form still on the page at the end that leads elsewhere on this
 * server: a plain click is handled in the page, and only a new tab would show it. The
 * specs write /admin/... where an answer names a page of the host on purpose.
 */
export const test = base.extend<{ appBase: string }>({
  appBase: ['/', { option: true }],
  page: async ({ page, appBase, baseURL }, run) => {
    if (appBase === '/') return run(page);
    const root = appBase.slice(0, -1);
    const outside: string[] = [];
    const check = (what: string, address: string) => {
      const url = new URL(address);
      if (!/^https?:$/.test(url.protocol) || !/(^|\.)localhost$/.test(url.hostname)) return;
      if (url.origin !== new URL(baseURL!).origin || !url.pathname.startsWith(appBase)) outside.push(`${what} ${address}`);
      else if (refusedInHost(what, '/' + url.pathname.slice(appBase.length))) outside.push(`refused: ${what} ${address}`);
    };
    page.context().on('request', (r) => check(r.method(), r.url()));
    // What the page's policy forbids is never requested, so only the console tells.
    // outbound.spec.ts tries outside.example on purpose.
    page.on('console', (m) => {
      if (/Content Security Policy/.test(m.text()) && !/\/\/outside\.example\//.test(m.text()) && m.location().url.includes(appBase)) outside.push(m.text());
    });
    page.on('framenavigated', (f) => { if (f === page.mainFrame()) check('address', f.url()); });
    const goto = page.goto.bind(page);
    page.goto = (url, options) => goto(url.startsWith('/') && !url.startsWith(appBase) ? root + url : url, options);
    await run(page);
    if (!page.isClosed()) {
      const links = await page.evaluate(() => [...document.querySelectorAll('a[href], img[src], form[action]')]
        .map(e => new URL((e.getAttribute('href') ?? e.getAttribute('src') ?? e.getAttribute('action'))!, document.baseURI).href));
      for (const link of links) {
        const url = new URL(link);
        if (!url.pathname.startsWith('/admin/')) check('link', link);
      }
    }
    expect(outside, `outside ${appBase}`).toEqual([]);
  },
});

/** The app's own path of a browser address, for a mock that runs under any base. */
export function appPathOf(address: string): string {
  return new URL(address).pathname.replace(/^\/munin(?=\/)/, '');
}

export { expect };
