import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { ev, tokens, type SseEvent } from './fixtures/sse';

// Live HTML preview, panel additions and the phone behaviour
// (docs/agent-track/ARTIFACT-PREVIEW-PLAN.md, Phases 1 and 3), in a real
// browser: the page's scripts really run, and the policy really blocks.

const CID = 'conv-e2e';

// A turn that writes a document with create_artifact, as the backend streams it.
function documentReply(id: string, title: string, content_type: string): SseEvent[] {
  const tc = `tc-${id}`;
  return [
    ev.conversation(CID), ev.routing('code'),
    ev.toolCall('create_artifact', { title, content_type }, tc),
    ev.toolResult(tc, { id, artifact_id: id, title, content_type, source: 'model_written', version: 1 }),
    ev.artifactCreated({ id, title, content_type, source: 'model_written' }),
    ...tokens(`Here is ${title}.`),
    ev.done(),
  ];
}

async function withDocument(page: Page, id: string, title: string, content_type: string, content: string) {
  await installMocks(page, { chatScript: documentReply(id, title, content_type) });
  // Registered after installMocks, so it wins for this artifact.
  await page.route(new RegExp(`/api/chats/[^/]+/artifacts/${id}(\\?.*)?$`), route => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({
      id, title, content_type, source: 'model_written', version: 1, latest_version: 1,
      content, change_summary: '', created_by: 'assistant',
      created_at: new Date(0).toISOString(), updated_at: new Date(0).toISOString(),
    }),
  }));
}

async function send(page: Page, prompt = 'make it') {
  await page.getByTestId('composer-textarea').fill(prompt);
  await page.getByTestId('composer-send').click();
}

const frameOf = (page: Page) => page.frameLocator('[data-testid="html-preview-frame"]');

test.describe('HTML preview', () => {
  test('a page the model wrote runs in the panel', async ({ page }) => {
    await withDocument(page, 'a-page', 'Counter', 'text/html',
      '<!DOCTYPE html><html><body><p id="out">waiting</p><script>document.getElementById("out").textContent = "ran";</script></body></html>');
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('#out')).toHaveText('ran');
  });

  test('the page reaches no network, and the panel says what it blocked', async ({ page }) => {
    // Chromium reports the attempt as a request that fails with "csp"; what
    // matters is that none reaches the network, where this route would see it.
    const reached: string[] = [];
    await page.route('https://example.org/**', route => { reached.push(route.request().url()); return route.fulfill({ body: '' }); });
    await withDocument(page, 'a-net', 'Leaky', 'text/html',
      '<p id="p">x</p><img src="https://example.org/pixel.png?d=secret"><script>fetch("https://example.org/api").catch(function () {});</script>');
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('#p')).toHaveText('x');
    await expect(page.getByText('Blocked example.org/pixel.png: previews have no network')).toBeVisible();
    await expect(page.getByText('Blocked example.org/api: previews have no network')).toBeVisible();
    expect(reached).toEqual([]);
  });

  test('a link asks first, and neither the app nor the frame navigates', async ({ page }) => {
    await withDocument(page, 'a-link', 'Links', 'text/html', '<a id="l" href="https://example.org/next">next</a>');
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('#l')).toBeVisible();
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);
    const before = page.url();
    await frameOf(page).locator('#l').click();
    await expect(page.getByTestId('preview-link')).toContainText('https://example.org/next');
    expect(page.url()).toBe(before);
    await expect(frameOf(page).locator('#l')).toBeVisible();
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByTestId('preview-link')).toBeHidden();
  });

  test('a link to a file of Munin leads to where the page is', async ({ page, appBase, baseURL }) => {
    await withDocument(page, 'a-own', 'Links', 'text/html', '<a id="l" href="/api/artifacts/conv-e2e/a1">file</a>');
    await page.goto('/');
    await send(page);
    await frameOf(page).locator('#l').click();
    await expect(page.getByTestId('preview-link')).toContainText(new URL(`${appBase}api/artifacts/conv-e2e/a1`, baseURL).href);
  });

  test('a page that sends its own frame elsewhere is put back', async ({ page }) => {
    // The app's own policy (frame-src) stops the request itself.
    const reached: string[] = [];
    await page.route('https://example.org/**', route => { reached.push(route.request().url()); return route.fulfill({ contentType: 'text/html', body: '<p id="away">elsewhere</p>' }); });
    await withDocument(page, 'a-nav', 'Mover', 'text/html',
      '<button id="go" onclick="location.href = \'https://example.org/\'">go</button>');
    await page.goto('/');
    await send(page);
    await frameOf(page).locator('#go').click();
    await expect(page.getByText('This page tried to open another address inside the preview, so it was reloaded.')).toBeVisible();
    await expect(frameOf(page).locator('#go')).toBeVisible();
    expect(reached).toEqual([]);
  });

  test('a Chart.js page draws with the bundled copy', async ({ page }) => {
    await withDocument(page, 'a-chart', 'Bars', 'text/html', [
      '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>',
      '<canvas id="c" width="300" height="150"></canvas>',
      '<script>new Chart(document.getElementById("c"), { type: "bar", data: { labels: ["a", "b"], datasets: [{ data: [1, 2] }] } });',
      'document.body.dataset.ok = typeof Chart;</script>',
    ].join(''));
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('body')).toHaveAttribute('data-ok', 'function', { timeout: 15_000 });
  });

  test('a Plotly page plots with the bundled copy and names the version swap', async ({ page }) => {
    await withDocument(page, 'a-plotly', 'Line', 'text/html', [
      '<script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>',
      '<div id="p" style="width:400px;height:300px"></div>',
      '<script>Plotly.newPlot("p", [{ x: [1, 2, 3], y: [2, 1, 3] }]);</script>',
    ].join(''));
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('.main-svg').first()).toBeAttached({ timeout: 20_000 });
    await expect(page.getByText('Plotly 2.27.0 requested, 4.3.0 provided')).toBeVisible();
  });

  test('the card in the message runs nothing until it is opened', async ({ page }) => {
    await withDocument(page, 'a-card', 'Pong', 'text/html', '<p id="out">pong</p>');
    await page.goto('/');
    await send(page);
    const card = page.getByTestId('html-card');
    await expect(card).toContainText('Tap to run');
    await expect(page.getByTestId('inline-artifacts').locator('iframe')).toHaveCount(0);
    await page.getByTestId('artifact-panel').getByRole('button', { name: 'Close artifacts' }).click();
    await card.click();
    await expect(frameOf(page).locator('#out')).toHaveText('pong');
  });

  test('full screen keeps the running page and comes back', async ({ page }) => {
    await withDocument(page, 'a-fs', 'Clock', 'text/html',
      '<p id="n">0</p><script>var n = 0; setInterval(function () { document.getElementById("n").textContent = String(++n); }, 50);</script>');
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('#n')).not.toHaveText('0');
    await page.getByTestId('enter-fullscreen').click();
    const stage = page.getByTestId('artifact-stage');
    await expect(stage).toHaveAttribute('data-fullscreen', /native|cover/);
    const box = await stage.boundingBox();
    const vp = page.viewportSize()!;
    expect(box!.width).toBeGreaterThanOrEqual(vp.width - 1);
    // The counter kept going: the frame was not reloaded.
    const n = Number(await frameOf(page).locator('#n').textContent());
    expect(n).toBeGreaterThan(0);
    await page.getByTestId('exit-fullscreen').click();
    await expect(stage).not.toHaveAttribute('data-fullscreen', /.+/);
    expect(Number(await frameOf(page).locator('#n').textContent())).toBeGreaterThanOrEqual(n);
  });

  test('Preview and Source switch, and the choice sticks for the next page', async ({ page }) => {
    await withDocument(page, 'a-src', 'Source me', 'text/html', '<p id="s">body</p>');
    await page.goto('/');
    await send(page);
    await expect(frameOf(page).locator('#s')).toHaveText('body');
    await page.getByRole('tab', { name: 'Source' }).click();
    await expect(page.getByTestId('artifact-source')).toContainText('<p id="s">body</p>');
    await page.reload();
    await page.getByTestId('artifacts-button').click();
    await page.getByTestId('artifact-item').filter({ hasText: 'Source me' }).click();
    await expect(page.getByRole('tab', { name: 'Source' })).toHaveAttribute('aria-selected', 'true');
  });
});

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200" viewBox="0 0 300 200"><rect width="300" height="200" fill="#cde"/><circle cx="150" cy="100" r="60" fill="#147"/></svg>';

for (const [name, viewport] of [['portrait', { width: 390, height: 844 }], ['landscape', { width: 844, height: 390 }]] as const) {
  test.describe(`on a phone, ${name}`, () => {
    test.use({ viewport, hasTouch: true });

    test('a ready bar replaces auto-open, opens the page, and Back closes it', async ({ page }) => {
      await withDocument(page, 'a-phone', 'Pong', 'text/html', '<p id="out">pong</p>');
      await page.goto('/');
      await send(page);
      const bar = page.getByTestId('preview-ready');
      await expect(bar).toContainText('Preview ready: Pong');
      await expect(page.getByTestId('artifact-panel')).toBeHidden();
      // Above the composer, never over it.
      const b = (await bar.boundingBox())!;
      const c = (await page.getByTestId('composer-textarea').boundingBox())!;
      expect(b.y + b.height).toBeLessThanOrEqual(c.y);
      const chatUrl = page.url();
      await bar.getByRole('button', { name: 'Open' }).click();
      await expect(frameOf(page).locator('#out')).toHaveText('pong');
      await page.goBack();
      await expect(page.getByTestId('artifact-panel')).toBeHidden();
      expect(page.url()).toBe(chatUrl);
      await expect(page.getByTestId('composer-textarea')).toBeVisible();
    });

    test('full screen covers the screen and Back leaves it, not the panel', async ({ page }) => {
      await withDocument(page, 'a-cover', 'Game', 'text/html', '<p id="g">game</p>');
      await page.goto('/');
      await send(page);
      await page.getByTestId('preview-ready').getByRole('button', { name: 'Open' }).click();
      await page.getByTestId('enter-fullscreen').click();
      const stage = page.getByTestId('artifact-stage');
      await expect(stage).toHaveAttribute('data-fullscreen', /native|cover/);
      const box = (await stage.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(viewport.height - 1);
      const frame = (await page.getByTestId('html-preview-frame').boundingBox())!;
      expect(frame.height).toBeGreaterThan(viewport.height * 0.6);
      if ((await stage.getAttribute('data-fullscreen')) === 'cover') {
        await page.goBack();
        await expect(stage).not.toHaveAttribute('data-fullscreen', /.+/);
        await expect(page.getByTestId('artifact-panel')).toBeVisible();
      } else {
        await page.getByTestId('exit-fullscreen').click();
      }
    });

    test('an SVG pinches, drags and double-taps back', async ({ page }) => {
      await withDocument(page, 'a-svg', 'Diagram', 'image/svg+xml', SVG);
      await page.goto('/');
      await send(page);
      await page.getByTestId('preview-ready').getByRole('button', { name: 'Open' }).click();
      const zoom = page.getByTestId('pan-zoom');
      await expect(zoom).toHaveAttribute('data-scale', '1.00');
      const r = (await zoom.boundingBox())!;
      const cx = r.x + r.width / 2;
      const cy = r.y + r.height / 2;
      const cdp = await page.context().newCDPSession(page);
      const touch = (type: 'touchStart' | 'touchMove' | 'touchEnd', pts: Array<[number, number]>) =>
        cdp.send('Input.dispatchTouchEvent', { type, touchPoints: pts.map(([x, y], id) => ({ x, y, id })) });
      // Pinch out.
      await touch('touchStart', [[cx - 20, cy], [cx + 20, cy]]);
      for (let d = 30; d <= 80; d += 10) await touch('touchMove', [[cx - d, cy], [cx + d, cy]]);
      await touch('touchEnd', []);
      const scale = Number(await zoom.getAttribute('data-scale'));
      expect(scale).toBeGreaterThan(1.5);
      // Drag with one finger.
      const before = await zoom.locator('div').first().getAttribute('style');
      await touch('touchStart', [[cx, cy]]);
      for (let d = 10; d <= 60; d += 10) await touch('touchMove', [[cx + d, cy + d]]);
      await touch('touchEnd', []);
      expect(await zoom.locator('div').first().getAttribute('style')).not.toBe(before);
      // Double tap.
      await touch('touchStart', [[cx, cy]]);
      await touch('touchEnd', []);
      await touch('touchStart', [[cx, cy]]);
      await touch('touchEnd', []);
      await expect(zoom).toHaveAttribute('data-scale', '1.00');
    });
  });
}
