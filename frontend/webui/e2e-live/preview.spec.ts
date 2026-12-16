import { existsSync, readFileSync } from 'node:fs';
import { extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect, type Page } from '@playwright/test';

// The NEW frontend against the REAL backend and model, before it is deployed
// (ARTIFACT-PREVIEW-PLAN.md, Phases 1 and 3). The browser opens the live chat
// site, but the page and its scripts come from the local build in
// frontend/static/chat (run `npm run build` first); /api, auth and everything
// else go to the live site with the signed-in session, as in production.
//
//   npm run build
//   MUNIN_LIVE_STATE=... npx playwright test -c playwright.live.config.ts --project=preview
//
// With MUNIN_PREVIEW=vps it tests the build deployed to static/chat-preview on
// the VPS instead (the Caddy preview switch, a `munin_preview=1` cookie), with
// nothing swapped in the browser.
//
// Each test asks the model for an artifact (real tokens), checks it, and
// deletes its chat. It does not sign out.

const DIST = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../static/chat');
const TYPES: Record<string, string> = {
  '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.json': 'application/json', '.woff2': 'font/woff2', '.webmanifest': 'application/manifest+json',
};

// A file the local build has: the app's own assets. Everything else is the live site's.
function localFile(pathname: string): string | null {
  if (pathname === '/' || pathname.startsWith('/c/') || pathname === '/index.html') return join(DIST, 'index.html');
  const file = join(DIST, pathname);
  return file.startsWith(DIST) && existsSync(file) && !pathname.endsWith('/') ? file : null;
}

async function serveLocalBuild(page: Page, origin: string) {
  expect(existsSync(join(DIST, 'index.html')), 'run `npm run build` first').toBeTruthy();
  await page.route(`${origin}/**`, (route) => {
    const url = new URL(route.request().url());
    const file = url.pathname.startsWith('/api/') ? null : localFile(url.pathname);
    if (!file) return route.continue();
    return route.fulfill({
      body: readFileSync(file),
      contentType: TYPES[extname(file)] ?? 'application/octet-stream',
      headers: { 'cache-control': 'no-cache', 'x-served-by': 'local-build' },
    });
  });
}

function chatIdFrom(page: Page): string | null {
  return new URL(page.url()).pathname.match(/^\/c\/(.+)$/)?.[1] ?? null;
}

async function ask(page: Page, prompt: string) {
  await page.getByTestId('composer-textarea').fill(prompt);
  await page.getByTestId('composer-send').click();
}

const frameOf = (page: Page) => page.frameLocator('[data-testid="html-preview-frame"]');

test.describe.configure({ mode: 'serial' });

const ON_VPS = process.env.MUNIN_PREVIEW === 'vps';

test.beforeEach(async ({ page, context, baseURL }) => {
  const origin = new URL(baseURL!);
  if (ON_VPS) {
    await context.addCookies([{ name: 'munin_preview', value: '1', domain: origin.hostname, path: '/', secure: true, httpOnly: true, sameSite: 'Lax' }]);
  } else {
    await serveLocalBuild(page, origin.origin);
  }
});

test('the new build is what the browser runs', async ({ page }) => {
  const nav = page.waitForResponse((r) => r.request().isNavigationRequest());
  await page.goto('/');
  if (ON_VPS) {
    // The preview build has the panel's Preview/Source code; the live one does not.
    const scripts = await page.locator('script[src*="/assets/index-"]').evaluateAll((els) => els.map((e) => (e as HTMLScriptElement).src));
    const js = await (await page.request.get(scripts[0])).text();
    expect(js, 'the preview switch serves the new build').toContain('html-preview-frame');
  } else {
    expect((await nav).headers()['x-served-by']).toBe('local-build');
  }
  await expect(page.getByTestId('composer-textarea')).toBeVisible();
});

test('a real model-made web page runs in the panel, with Chart.js from the bundle', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  let chatId: string | null = null;
  try {
    await page.goto('/');
    await ask(page, [
      'Playwright live check, please do exactly this and nothing else:',
      'call create_artifact with title "Preview check", content_type "text/html", and as content one complete HTML page that',
      'loads Chart.js with <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>,',
      'draws a bar chart of three values in a <canvas id="chart">,',
      'and has a <button id="go"> that sets the text of <p id="out"> to "clicked".',
      'No other tools, no clarifying questions.',
    ].join(' '));

    // The model writes the page; the panel opens by itself on a wide screen.
    const frame = page.getByTestId('html-preview-frame');
    await expect(frame).toBeVisible({ timeout: 180_000 });
    chatId = chatIdFrom(page);

    // Chart.js came from the bundle, not the CDN, and drew.
    expect(await frame.getAttribute('srcdoc')).not.toContain('cdn.jsdelivr.net/npm/chart.js');
    await expect(frameOf(page).locator('canvas').first()).toBeVisible({ timeout: 20_000 });
    const srcdoc = (await frame.getAttribute('srcdoc')) ?? '';
    expect(srcdoc, 'the CDN tag was swapped for the bundled copy').toContain('data-munin-library');
    // Chart.js registered the canvas, so it really drew.
    await expect.poll(() => frameOf(page).locator('canvas').first().evaluate(
      (c) => Boolean((window as unknown as { Chart?: { getChart(el: Element): unknown } }).Chart?.getChart(c)),
    ), { timeout: 20_000 }).toBe(true);
    await expect(page.getByText(/Blocked .*chart/i)).toHaveCount(0);

    // The page's own script runs.
    const go = frameOf(page).locator('#go');
    if (await go.count()) {
      await go.click();
      await expect(frameOf(page).locator('#out')).toHaveText(/clicked/i);
    }

    // Source shows the model's HTML, with the CDN tag it wrote.
    await page.getByRole('tab', { name: 'Source' }).click();
    await expect(page.getByTestId('artifact-source')).toContainText('<canvas');
    await page.getByRole('tab', { name: 'Preview' }).click();

    // Full screen and back, with the page still there.
    await page.getByTestId('enter-fullscreen').click();
    await expect(page.getByTestId('artifact-stage')).toHaveAttribute('data-fullscreen', /native|cover/);
    await page.getByTestId('exit-fullscreen').click();
    await expect(frameOf(page).locator('canvas').first()).toBeVisible();

    // The card in the reply runs nothing.
    await expect(page.getByTestId('inline-artifacts').locator('iframe')).toHaveCount(0);
    expect(errors).toEqual([]);
  } finally {
    chatId ??= chatIdFrom(page);
    if (chatId) await page.request.delete(`/api/chats/${chatId}`);
  }
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test('a real model-made SVG waits behind the ready bar, zooms, and Back closes the panel', async ({ page }) => {
    let chatId: string | null = null;
    try {
      await page.goto('/');
      // The session was saved on a wide screen with the sidebar open, which a
      // phone shows as the menu drawer over the chat: close it as a person would.
      const closeMenu = page.getByRole('button', { name: 'Close menu' });
      if (await closeMenu.isVisible()) await closeMenu.click();
      await ask(page, [
        'Playwright live check, please do exactly this and nothing else:',
        'call create_artifact with title "SVG check", content_type "image/svg+xml",',
        'and as content a small SVG (width 300, height 200) of a blue circle on a light background.',
        'No other tools, no clarifying questions.',
      ].join(' '));

      const bar = page.getByTestId('preview-ready');
      await expect(bar).toBeVisible({ timeout: 180_000 });
      chatId = chatIdFrom(page);
      await expect(page.getByTestId('artifact-panel')).toBeHidden();
      const b = (await bar.boundingBox())!;
      const c = (await page.getByTestId('composer-textarea').boundingBox())!;
      expect(b.y + b.height).toBeLessThanOrEqual(c.y);

      const chatUrl = page.url();
      await bar.getByRole('button', { name: 'Open' }).click();
      const zoom = page.getByTestId('pan-zoom');
      await expect(zoom).toBeVisible();
      await page.getByRole('button', { name: 'Zoom in' }).click();
      await expect(zoom).toHaveAttribute('data-scale', '1.50');

      await page.goBack();
      await expect(page.getByTestId('artifact-panel')).toBeHidden();
      expect(page.url()).toBe(chatUrl);
    } finally {
      chatId ??= chatIdFrom(page);
      if (chatId) await page.request.delete(`/api/chats/${chatId}`);
    }
  });
});
