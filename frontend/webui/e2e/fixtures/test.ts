import { test as base, expect } from '@playwright/test';

/**
 * Playwright's `test`, for a page that may sit under a host application's path. A
 * project sets `appBase` (playwright.config.ts). The specs are the same for both and
 * write app addresses: `page.goto('/c/x')` opens /munin/c/x in the second.
 *
 * Under a path the page has to stay there. Any request to this server, or to another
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
    };
    page.context().on('request', (r) => check(r.method(), r.url()));
    page.on('framenavigated', (f) => { if (f === page.mainFrame()) check('address', f.url()); });
    const goto = page.goto.bind(page);
    page.goto = (url, options) => goto(url.startsWith('/') && !url.startsWith(appBase) ? root + url : url, options);
    await run(page);
    if (!page.isClosed()) {
      const links = await page.evaluate(() => [...document.querySelectorAll('a[href], img[src], form[action]')]
        .map(e => new URL((e.getAttribute('href') ?? e.getAttribute('src') ?? e.getAttribute('action'))!, document.baseURI).href));
      for (const link of links) {
        const url = new URL(link);
        if (url.origin === new URL(baseURL!).origin && !url.pathname.startsWith('/admin/')) check('link', link);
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
