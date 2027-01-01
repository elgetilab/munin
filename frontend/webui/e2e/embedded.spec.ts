import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { conversationSummary, ME } from './fixtures/scenarios';
import { ev, tokens } from './fixtures/sse';

// What only shows with the page under a host application's path, or must be the same
// there and at the root. Every other spec runs under the path as well
// (playwright.config.ts).

const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAEBgIApD5fRAAAAABJRU5ErkJggg==', 'base64');

const answer = (text: string) => [ev.conversation('conv-e2e'), ev.routing('chat'), ...tokens(text), ev.done()];

async function ask(page: { getByTestId: Page['getByTestId'] }) {
  await page.getByTestId('composer-textarea').fill('hello');
  await page.getByTestId('composer-send').click();
}

test.describe('in a host application', () => {
  test.skip(({ appBase }) => appBase === '/', 'the page is not in one');

  test('the page runs in a frame of another page of the host', async ({ page }) => {
    await installMocks(page, { chatScript: answer('See ![plot](/api/artifacts/conv-e2e/a1).') });
    await page.route('**/api/artifacts/conv-e2e/a1', r => r.fulfill({ contentType: 'image/png', body: PNG }));
    // The host's own page, inside the path only so that the check of the path stays on.
    await page.route('**/munin/host-page', r => r.fulfill({
      contentType: 'text/html', body: '<!doctype html><title>Host</title><iframe src="/munin/" style="width:1200px;height:700px"></iframe>',
    }));
    await page.goto('/munin/host-page');
    const munin = page.frameLocator('iframe');
    await ask(munin);
    const plot = munin.getByRole('img', { name: 'plot' });
    await expect(plot).toHaveJSProperty('naturalWidth', 1);
    await expect(plot).toHaveAttribute('src', '/munin/api/artifacts/conv-e2e/a1');
    await expect.poll(() => page.frames()[1].evaluate(() => location.pathname)).toBe('/munin/c/conv-e2e');
    // The host's page is where it was, and Back and Forward still work in the frame.
    expect(page.url()).toMatch(/\/munin\/host-page$/);
    await munin.getByRole('link', { name: 'Knowledge', exact: true }).first().click();
    await expect.poll(() => page.frames()[1].evaluate(() => location.pathname)).toBe('/munin/knowledge');
    await page.frames()[1].evaluate(() => history.back());
    await expect(munin.getByTestId('composer-textarea')).toBeVisible();
    await expect.poll(() => page.frames()[1].evaluate(() => location.pathname)).toBe('/munin/c/conv-e2e');
  });

  test('an image of the host in an answer is not loaded, a link to it asks', async ({ page }) => {
    await installMocks(page, { chatScript: answer('![spy](/admin/delete?id=1) ![up](/api/../admin/x) ![semicolon](/munin/..;/admin/x) and [the host](/admin/settings)') });
    await page.goto('/');
    await ask(page);
    await expect(page.getByRole('link', { name: 'Image: spy' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Image: up' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Image: semicolon' })).toBeVisible();
    await page.getByRole('link', { name: 'the host' }).click();
    await expect(page.getByTestId('open-link-address')).toHaveText(/^http:\/\/localhost:\d+\/admin\/settings$/);
  });

  test('the theme cookie is for the path, and wins over one of the host', async ({ page, context }) => {
    await context.addCookies([{ name: 'munin_theme', value: 'dark', url: new URL('/', page.url() === 'about:blank' ? 'http://localhost' : page.url()).href }]);
    await installMocks(page);
    await page.goto('/');
    await page.getByTestId('theme-toggle').click();
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
    const cookies = (await context.cookies()).filter(c => c.name === 'munin_theme').map(c => [c.path, c.domain, c.value]);
    expect(cookies.sort()).toEqual([['/', 'localhost', 'dark'], ['/munin/', 'localhost', 'light']]);
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
    expect(await page.evaluate(() => document.cookie)).toMatch(/munin_theme=light;.*munin_theme=dark/);
  });

  test('there is no install banner', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() => localStorage.setItem('munin_pwa_first_reply_visit', 'an-earlier-visit'));
    await installMocks(page);
    await page.goto('/');
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    await page.waitForTimeout(3500);
    await expect(page.getByText(/^Install Munin/)).toBeHidden();
  });
});

test.describe('as an app of its own', () => {
  test.use({ serviceWorkers: 'allow' });

  test('there is a service worker and a manifest at the root, and neither in a host', async ({ page, appBase }) => {
    await installMocks(page);
    // Asking for one is wrong in a host, also when the server there has no sw.js.
    await page.addInitScript(() => {
      const asked: string[] = [];
      Object.assign(window, { asked });
      const register = ServiceWorkerContainer.prototype.register;
      ServiceWorkerContainer.prototype.register = function (...args) { asked.push(String(args[0])); return register.apply(this, args); };
    });
    await page.goto('/');
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    const own = appBase === '/' ? 1 : 0;
    await page.waitForLoadState('load');
    if (own) await page.waitForFunction(async () => (await navigator.serviceWorker.getRegistrations()).length > 0);
    await expect(page.locator('link[rel="manifest"]')).toHaveCount(own);
    expect(await page.evaluate(() => (window as unknown as { asked: string[] }).asked)).toEqual(own ? ['/sw.js'] : []);
    expect(await page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).map(r => new URL(r.scope).pathname)))
      .toEqual(own ? ['/'] : []);
  });
});

test('another site may not show the page in a frame, and the policy is why', async ({ page, appBase, baseURL }) => {
  await installMocks(page);
  const munin = new URL(appBase, baseURL).href;
  let withPolicy = true;
  // Handed on by the test, because the browser keeps a site outside this machine from
  // asking localhost at all, and would hide whether the policy works.
  await page.route(munin, async r => {
    const response = await r.fetch();
    const headers = response.headers();
    if (!withPolicy) delete headers['content-security-policy'];
    await r.fulfill({ response, headers });
  });
  await page.route('http://other.example/', r => r.fulfill({
    contentType: 'text/html', body: `<!doctype html><iframe src="${munin}"></iframe>`,
  }));
  await page.goto('http://other.example/');
  await expect.poll(() => page.frames()[1]?.url()).toBe('chrome-error://chromewebdata/');

  withPolicy = false;
  await page.goto('http://other.example/');
  await expect.poll(() => page.frames()[1]?.url()).toBe(munin);
});

test('the parts of the build load from where the page is', async ({ page, appBase }) => {
  await installMocks(page);
  // The mocks blank out /shared, where the logos and fonts are.
  await page.route('**/shared/**', r => r.continue());
  const failed: string[] = [];
  page.on('response', r => { if (r.status() >= 400 && !/\/api\//.test(r.url())) failed.push(r.url()); });
  const fonts: string[] = [];
  page.on('response', r => { if (/\.woff2/.test(r.url())) fonts.push(new URL(r.url()).pathname); });
  await page.goto('/');
  await expect(page.getByTestId('composer-textarea')).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(fonts.length).toBeGreaterThan(0);
  for (const f of fonts) expect(f).toMatch(new RegExp(`^${appBase}(shared|assets)/`));
  expect(failed).toEqual([]);
});

test('a voice call loads its detector from where the page is', async ({ page, appBase, context }) => {
  await context.addInitScript(() => {
    // A silent microphone. The test browser has none.
    navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
  });
  await installMocks(page);
  await page.route('**/api/voice/status', r => r.fulfill({ json: { enabled: true, call_mode: true, voices: {} } }));
  const loaded = new Map<string, number>();
  page.on('response', r => { const p = new URL(r.url()).pathname; if (p.includes('/vad/')) loaded.set(p, r.status()); });
  await page.goto('/');
  await page.getByRole('button', { name: /voice call/i }).first().click();
  await expect.poll(() => [...loaded.keys()].map(p => p.split('/').pop()).sort(), { timeout: 15_000 })
    .toEqual(['ort-wasm-simd-threaded.mjs', 'ort-wasm-simd-threaded.wasm', 'silero_vad_v5.onnx']);
  // The audio worklet's own request is not reported, but without it nothing listens.
  await expect(page.getByText('Listening', { exact: true })).toBeVisible();
  for (const [path, status] of loaded) {
    expect(status, path).toBe(200);
    expect(path.startsWith(`${appBase}vad/`), path).toBe(true);
  }
});

test('the notes of the person before are gone when somebody else signs in', async ({ page }) => {
  const mocks = await installMocks(page, { conversations: [conversationSummary('theirs', 'Their chat')] });
  let user = 'u1';
  await page.route(/\/auth\/me$/, r => r.fulfill({ json: { ...ME, user } }));
  await page.goto('/');
  await expect(page.getByText('Their chat')).toBeVisible();
  const notes = () => page.evaluate(() => [localStorage.getItem('munin_last_user'), localStorage.getItem('munin.active_stream'), localStorage.getItem('host')]);
  await expect.poll(notes).toEqual(['u1', null, null]);
  const leave = () => page.evaluate(() => {
    localStorage.setItem('munin.active_stream', JSON.stringify({ stream_id: 's', conversation_id: 'theirs' }));
    localStorage.setItem('munin-workspace', JSON.stringify({ state: { reportedChats: ['theirs'], isEphemeral: true }, version: 0 }));
    localStorage.setItem('host', 'kept');
  });

  // The same person: the running answer opens, as it always did.
  await leave();
  await page.goto('/');
  await expect(page).toHaveURL(/\/c\/theirs$/);

  await leave();
  user = 'u2';
  mocks.conversations = [];
  const opened: string[] = [];
  page.on('request', r => { if (/\/api\/chats\/theirs/.test(r.url())) opened.push(r.url()); });
  await page.goto('/?project=p1');
  await expect.poll(notes).toEqual(['u2', null, 'kept']);
  await expect(page.getByTestId('composer-textarea')).toBeVisible();
  await expect(page.getByTestId('ephemeral-toggle')).toHaveAttribute('aria-pressed', 'false');
  await expect(page).toHaveURL(/\/$/);
  expect(opened).toEqual([]);
});

const workspace = (page: Page) => page.evaluate(() => JSON.parse(localStorage.getItem('munin-workspace') ?? '{}').state ?? null);

test('a tab of the person before starts again when somebody else signs in in another', async ({ page, context }) => {
  const mocks = await installMocks(page, { conversations: [conversationSummary('theirs', 'Their chat')] });
  let user = 'u1';
  const me = (p: Page) => p.route(/\/auth\/me$/, r => r.fulfill({ json: { ...ME, user } }));
  await me(page);
  await page.addInitScript(() => {
    if (!localStorage.getItem('munin_last_user')) localStorage.setItem('munin-workspace', JSON.stringify({ state: { reportedChats: ['theirs'], isEphemeral: false }, version: 0 }));
  });
  await page.goto('/');
  await expect(page.getByText('Their chat')).toBeVisible();
  expect((await workspace(page)).reportedChats).toEqual(['theirs']);

  user = 'u2';
  mocks.conversations = [];
  const second = await context.newPage();
  await installMocks(second);
  await me(second);
  await second.goto(page.url());
  await expect(second.getByTestId('composer-textarea')).toBeVisible();

  await expect(page.getByText('Their chat')).toBeHidden();
  await expect(page.getByTestId('composer-textarea')).toBeVisible();
  await page.getByTestId('ephemeral-toggle').click();
  await expect.poll(() => workspace(page)).toEqual({ reportedChats: [], isEphemeral: true });
});

test('a question waits for who is asking, and what was typed stays', async ({ page }) => {
  await installMocks(page);
  let answer = () => {};
  const asked = new Promise<void>(resolve => { answer = resolve; });
  await page.route(/\/auth\/me$/, async r => { await asked; await r.fulfill({ json: { ...ME, user: 'u2' } }); });
  await page.addInitScript(() => {
    if (localStorage.getItem('munin_last_user')) return;
    localStorage.setItem('munin_last_user', 'u1');
    localStorage.setItem('munin-workspace', JSON.stringify({ state: { reportedChats: [], isEphemeral: true }, version: 0 }));
    sessionStorage.setItem('munin_session_started', '1');
  });
  const sent: Array<{ ephemeral?: boolean }> = [];
  page.on('request', r => { if (r.method() === 'POST' && /\/api\/chat\/completions$/.test(r.url())) sent.push(r.postDataJSON()); });
  await page.goto('/');
  const box = page.getByTestId('composer-textarea');
  await box.fill('typed text');
  await box.press('Enter');
  await expect(page.getByTestId('composer-send')).toBeDisabled();
  expect(sent).toEqual([]);
  answer();
  await expect(page.getByTestId('composer-send')).toBeEnabled();
  await expect(box).toHaveValue('typed text');
  await expect(page.getByTestId('ephemeral-toggle')).toHaveAttribute('aria-pressed', 'false');
  await box.press('Enter');
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0].ephemeral ?? false).toBe(false);
});

test('the running answer does not open when nobody can say who is asking', async ({ page }) => {
  await installMocks(page);
  await page.route(/\/auth\/me$/, r => r.fulfill({ status: 503, body: '' }));
  await page.addInitScript(() => {
    localStorage.setItem('munin_last_user', 'u1');
    localStorage.setItem('munin.active_stream', JSON.stringify({ stream_id: 's', conversation_id: 'theirs' }));
  });
  const opened: string[] = [];
  page.on('request', r => { if (/\/api\/chats\/theirs/.test(r.url())) opened.push(r.url()); });
  await page.goto('/');
  // A chat is still possible.
  await ask(page);
  await expect(page).toHaveURL(/\/c\/conv-e2e$/);
  expect(opened).toEqual([]);
});
