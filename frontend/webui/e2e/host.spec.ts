import type { Page, Route } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { appPathOf, expect, refusedInHost, test } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { installJobsMocks } from './fixtures/jobs';
import * as S from './fixtures/scenarios';
import { formatFailures, measureContrast } from './fixtures/contrast';
import { ev, tokens } from './fixtures/sse';

// What is missing, what stays, and how the page says that there is no access, as part
// of a host application (docs/adr/0016-embedded-mode.md, D7). fixtures/test.ts fails
// every test here that asks for something the gateway refuses in this mode.
test.skip(({ appBase }) => appBase === '/', 'the page is not in a host application');

const AT = '2026-12-31T10:00:00+00:00';
const ME = { ...S.ME, user: 'h-me', login_email: S.ME.email, nickname: '' };
const USERS = [
  { key: 'h-ada', name: 'Ada Test', email: 'ada@test.local', groups: ['Lab', 'Biology'], admin: false, blocked: false },
  { key: 'h-bob', name: 'Bob Test', email: null, groups: [], admin: false, blocked: true },
  { key: 'h-me', name: 'E2E Tester', email: S.ME.email, groups: ['Lab'], admin: true, blocked: false },
].map(u => ({ ...u, created_at: AT, updated_at: AT }));
const SITE = ['Home', 'Search papers', 'Docs', 'Upload', 'Munin Code', 'Help', 'Sign out', 'Upload papers', 'Cite Munin'];

const json = (body: unknown, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });

async function installHost(page: Page, me: object = ME) {
  const mocks = await installMocks(page, { conversations: [S.conversationSummary('cA', 'Conversation A')] });
  await page.route(/\/auth\/me$/, r => r.fulfill(json(me)));
  return mocks;
}

async function installAdmin(page: Page, users = USERS) {
  const mocks = await installHost(page);
  const blocks: Record<string, unknown> = { 'h-bob': { blocked: true, reason: 'left', by: 'host', at: AT } };
  const last_seen_at = new Date().toISOString();
  const seen = [{ email: 'ada@test.local', user: 'h-ada', last_seen_at, source: 'browser' }, { email: 'h-bob', user: 'h-bob', last_seen_at, source: 'browser' }];
  await page.route('**/api/usage/me', r => r.fulfill(json({ ...S.USAGE, is_admin: true })));
  await page.route('**/api/usage/admin/activity', r => r.fulfill(json({ online: seen, recent: [], all_users: seen, total: 2 })));
  await page.route('**/api/usage/admin', r => r.fulfill(json({
    period: '2026-12', total_tokens: 5, total_requests: 2, active_users: 2, tools_usage: {},
    top_users: seen.map(u => ({ ...u, tokens: 2, requests: 1, by_source: { browser: { tokens: 2, requests: 1 } } })),
  })));
  await page.route('**/api/admin/host-users*', r => r.fulfill(json({ users, total: users.length })));
  await page.route('**/api/admin/user-blocks', r => r.fulfill(json({ users: blocks })));
  await page.route('**/api/admin/user-blocks/*', r => {
    const key = new URL(r.request().url()).pathname.split('/').pop()!;
    const { blocked, reason } = r.request().postDataJSON() as { blocked: boolean; reason?: string };
    const entry = { blocked, reason: reason ?? '', by: ME.email, at: AT };
    if (blocked) blocks[key] = entry;
    else delete blocks[key];
    return r.fulfill(json({ user_key: key, ...entry, confirmed: true, waiting: [] }));
  });
  return mocks;
}

/** Nothing of Munin's own site is on the page, and no user key is. */
async function expectPartOfTheHost(page: Page) {
  for (const name of SITE) {
    for (const role of ['link', 'button', 'menuitem'] as const) {
      await expect(page.getByRole(role, { name, exact: true }), `${role} ${name}`).toHaveCount(0);
    }
  }
  await expect(page.locator('#munin-support-btn, form[action]')).toHaveCount(0);
  await expect(page.getByRole('link', { name: /^Munin$/ })).toHaveCount(0);
  expect(await page.locator('body').innerText()).not.toMatch(/\bh-[a-z0-9]/);
}

const openMenu = (page: Page) => page.getByRole('button', { name: /E2E Tester/ }).first().click();

test('every panel opens, without the parts that only Munin itself has', async ({ page }) => {
  const asked = new Set<string>();
  page.on('request', r => {
    const path = new URL(r.url()).pathname;
    if (!/^\/munin\/(assets|shared)\//.test(path)) asked.add(`${r.method()} ${path.slice('/munin'.length)}`);
  });
  await installAdmin(page);
  const broker = await installJobsMocks(page);
  broker.seed({ name: 'sum check', state: 'running', started_at: AT, user_key: 'h-bob', user_email: 'h-bob' });
  await page.goto('/');
  await expect(page.getByText('Conversation A')).toBeVisible();
  await expect(page.getByRole('banner').getByRole('link', { name: 'Knowledge', exact: true })).toBeVisible();
  await expect(page.getByAltText('Munin').first()).toBeVisible();
  await expectPartOfTheHost(page);

  await page.getByTestId('composer-textarea').fill('hello');
  await page.getByTestId('composer-send').click();
  await expect(page).toHaveURL(/\/c\/conv-e2e$/);

  await openMenu(page);
  await expect(page.getByRole('menuitem', { name: 'Settings' })).toBeVisible();
  // The rest is for a narrow window, and hidden here with its line.
  await expect(page.getByRole('menuitem').filter({ visible: true })).toHaveText([/Settings/, /Admin/]);
  await expectPartOfTheHost(page);

  await page.getByRole('menuitem', { name: 'Settings' }).click();
  await expect(page.getByRole('tab')).toHaveText(['General', 'Personalization', 'Documents', 'Credit']);
  const account = page.getByRole('region', { name: 'Account' });
  await expect(account).toContainText('E2E Tester');
  await expect(account).toContainText('e2e@test.local');
  await expect(account).toContainText('These come from the application that Munin is part of');
  await expect(account.locator('input, button, a')).toHaveCount(0);
  for (const name of ['Personalization', 'Documents', 'Credit']) {
    await page.getByRole('tab', { name }).click();
    await expect(page.getByRole('tabpanel')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expectPartOfTheHost(page);
  }
  await expect(page.getByRole('button', { name: 'Show my usage' })).toBeVisible();

  await openMenu(page);
  await page.getByRole('menuitem', { name: 'Admin' }).click();
  await expect(page.getByRole('heading', { name: 'Admin Dashboard' })).toBeVisible();
  for (const name of ['Activity', 'Usage', 'Metrics', 'Review', 'Compute', 'Users', 'Announcement']) {
    await page.getByRole('button', { name, exact: true }).click();
    await page.waitForLoadState('networkidle');
    await expectPartOfTheHost(page);
  }
  await expect(page.getByRole('button', { name: 'Groups', exact: true })).toHaveCount(0);

  for (const path of ['/knowledge', '/compute', '/compute/new']) {
    await page.goto(path);
    await expect(page.getByRole('banner').getByText('Munin', { exact: true })).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expectPartOfTheHost(page);
  }

  const list = [...asked].sort();
  expect(list.filter(a => refusedInHost(a.split(' ')[0], a.split(' ')[1]))).toEqual([]);
  // Each panel really asked for its data, so the check above means something.
  for (const need of ['GET /auth/me', 'GET /api/documents', 'GET /api/admin/host-users', 'GET /api/admin/user-blocks', 'GET /api/usage/admin', 'GET /api/admin/jobs', 'GET /api/jobs']) {
    expect(list).toContain(need);
  }
  if (process.env.MUNIN_ADDRESSES) writeFileSync(process.env.MUNIN_ADDRESSES, list.join('\n') + '\n');
});

test('people are named in the admin tabs, also those without an address', async ({ page }) => {
  await installAdmin(page);
  const broker = await installJobsMocks(page);
  broker.seed({ name: 'sum check', state: 'running', started_at: AT, user_key: 'h-bob', user_email: 'h-bob' });
  await page.goto('/?admin=groups');       // a tab that is not here opens the first one
  await expect(page.getByText('Ada Test').first()).toBeVisible();
  await expect(page.getByText('Bob Test').first()).toBeVisible();
  await expect(page.getByText('h-bob')).toHaveCount(0);
  await page.getByRole('button', { name: 'Usage', exact: true }).click();
  await expect(page.getByRole('row', { name: /Bob Test/ })).toBeVisible();
  await expect(page.getByRole('columnheader', { name: 'API' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Compute', exact: true }).click();
  await expect(page.getByRole('row', { name: /Bob Test/ })).toContainText('sum check');
  const asked = page.waitForRequest(r => /\/api\/admin\/jobs\?.*user=h-ada/.test(r.url()));
  await page.getByLabel('User', { exact: true }).selectOption({ label: 'Ada Test (ada@test.local)' });
  await page.getByRole('button', { name: 'Filter' }).click();
  await asked;
});

for (const [label, size] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`an admin finds and blocks a user of the host, on a ${label}`, async ({ page }) => {
    await page.setViewportSize(size);
    await installAdmin(page);
    await page.goto('/?admin=users');
    await expect(page.getByRole('row', { name: /Bob Test/ }).getByText('Blocked')).toBeInViewport();
    await expect(page.getByRole('row', { name: /E2E Tester/ }).getByRole('cell', { name: 'Yes' })).toHaveCount(1);
    const search = page.getByRole('searchbox', { name: /Search users/ });
    await search.fill('biology');
    await expect(page.getByRole('table', { name: 'Users' }).getByRole('row')).toHaveCount(2);

    await page.getByRole('button', { name: 'Access of Ada Test' }).click();
    const dialog = page.getByRole('dialog', { name: 'Ada Test' });
    await expect(dialog).not.toContainText(/API|Munin Code/);
    await dialog.getByRole('button', { name: 'Block access' }).click();
    const ask = page.getByRole('alertdialog', { name: 'Block Ada Test?' });
    await expect(ask).not.toContainText(/API|signed out/);
    await page.keyboard.type('shared');
    await page.keyboard.press('Enter');
    await expect(dialog.getByRole('button', { name: 'Unblock' })).toBeVisible();
    expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
    await dialog.getByRole('button', { name: 'Close' }).last().click();
    await expect(page.getByRole('row', { name: /Ada Test/ }).getByText('Blocked')).toBeVisible();

    await search.fill('');
    await page.getByRole('button', { name: 'Access of Bob Test' }).click();
    await expect(page.getByRole('dialog')).toContainText('the application Munin is part of');
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: 'Access of E2E Tester' }).click();
    await expect(page.getByRole('dialog')).toContainText('This is you');
    await expect(page.getByRole('button', { name: 'Block access' })).toHaveCount(0);
  });
}

test('a long list shows in parts', async ({ page }) => {
  await installAdmin(page, Array.from({ length: 250 }, (_, i) => ({ ...USERS[0], key: `h-${i}`, name: `Person ${i}` })));
  await page.goto('/?admin=users');
  const rows = page.getByRole('table', { name: 'Users' }).getByRole('row');
  await expect(rows).toHaveCount(101);
  await page.getByRole('button', { name: 'Show more (150 left)' }).click();
  await expect(rows).toHaveCount(201);
});

test('a link to the API keys opens the first tab of Settings', async ({ page }) => {
  await installHost(page);
  await page.goto('/#api');
  await expect(page.getByRole('tab', { name: 'General' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByText('API key')).toHaveCount(0);
});

test('on a phone the account menu has Knowledge, and nothing of the site', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await installHost(page, { ...ME, email: '', login_email: '' });     // a person without an address
  await page.goto('/');
  await page.getByRole('button', { name: 'Show sidebar' }).click();
  await openMenu(page);
  await expect(page.getByRole('menuitem').filter({ visible: true })).toHaveText([/Settings/, /Knowledge/]);
  await expectPartOfTheHost(page);
  await page.getByRole('menuitem', { name: 'Settings' }).click();
  await expect(page.getByRole('region', { name: 'Account' })).not.toContainText('E-mail address');
});

test('the maintenance and sleeping pages lead nowhere else', async ({ page }) => {
  await installHost(page);
  let status: object = { ...S.STATUS, maintenance: { active: true, message: 'New disks.' } };
  await page.route('**/api/status', r => r.fulfill(json(status)));
  await page.goto('/');
  await expect(page.getByText('New disks.')).toBeVisible();
  await expectPartOfTheHost(page);
  status = { ...S.STATUS, vllm: { status: 'offline', next_start: null } };
  await page.goto('/');
  await expect(page.getByRole('heading', { name: /resting|offline/ })).toBeVisible();
  await expectPartOfTheHost(page);
});

test('the demo works under the path', async ({ page }) => {
  await installHost(page);
  const files: string[] = [];
  page.on('response', r => { if (/\/demo\//.test(r.url())) files.push(`${r.status()} ${new URL(r.url()).pathname}`); });
  await page.goto('/demo');
  await expect.poll(() => files).toContain('200 /munin/demo/demo.json');
  expect(files.filter(f => !f.startsWith('200 /munin/demo/'))).toEqual([]);
  await expect(page.getByTestId('session-notice')).toHaveCount(0);
});

// ── No access ──

type Answer = (r: Route) => Promise<void>;
const LOGIN = '<!doctype html><title>Host login</title><h1>Host login</h1>';
const hostPage = (status: number): Answer => r => r.fulfill({ status, contentType: 'text/html; charset=utf-8', body: LOGIN });
const ENDINGS: Record<string, Answer> = {
  '401 host_required': r => r.fulfill(json({ error: { code: 'host_required', message: 'x' } }, 401)),
  '401 of the host': hostPage(401),
  '403 of the host': hostPage(403),
  'its login page': hostPage(200),
  'a redirect to its login page': r => r.fulfill({ status: 302, headers: { location: '/munin/demo/../host-login' } }),
};

/** Counts what would be a loop, and fails on any way to a login. */
function watch(page: Page) {
  const seen = { checks: 0, loads: 0 };
  page.on('request', r => {
    if (/\/auth\/me$/.test(r.url())) seen.checks += 1;
    if (r.isNavigationRequest() && r.frame() === page.mainFrame()) seen.loads += 1;
  });
  return seen;
}

for (const [name, ending] of Object.entries(ENDINGS)) {
  test(`the session ends with ${name}: one notice, and the text outlives the reload`, async ({ page }) => {
    await page.clock.install();
    await installHost(page);
    const seen = watch(page);
    await page.goto('/');
    await expect(page.getByText('Conversation A')).toBeVisible();
    const composer = page.locator('#composer-textarea');
    await composer.fill('A question that took long to write');
    const over = /\/munin\/(api\/|auth\/me$)/;
    await page.route(over, ending);
    await composer.press('Enter');

    const notice = page.getByTestId('session-notice');
    await expect(notice).toContainText('Your session has ended.');
    await expect(notice.getByRole('link')).toHaveCount(0);
    await expect(composer).toHaveValue('A question that took long to write');
    await expect(page.getByTestId('composer-send')).toBeDisabled();
    await page.clock.runFor(120_000);
    await expect(page.getByRole('alert')).toHaveCount(1);
    expect(seen.loads).toBe(1);
    expect(seen.checks).toBeLessThan(5);

    // Typing goes on, and the last text counts.
    await composer.fill('A better question');
    await notice.getByRole('button', { name: 'Reload' }).click();
    await expect(page.getByTestId('access-page')).toContainText('Your session has ended');
    expect(seen.loads).toBe(2);
    // Signed in again at the host.
    await page.unroute(over, ending);
    await page.getByRole('button', { name: 'Reload' }).click();
    await expect(composer).toHaveValue('A better question');
    await expect(page.getByTestId('composer-send')).toBeEnabled();
    await page.reload();
    await expect(page.getByText('Conversation A')).toBeVisible();
    await expect(composer).toHaveValue('');
  });

  test(`no session on the first load, with ${name}: a page that says so`, async ({ page }) => {
    await page.clock.install();
    await installHost(page);
    await page.route(/\/munin\/(api\/|auth\/me$)/, ending);
    const seen = watch(page);
    await page.goto('/c/cA');
    await expect(page.getByTestId('access-page')).toContainText('Your session has ended');
    await expect(page.getByRole('link')).toHaveCount(0);
    await page.clock.runFor(120_000);
    expect(seen.loads).toBe(1);
    expect(seen.checks).toBeLessThan(5);
    await expect(page).toHaveURL(/\/munin\/c\/cA$/);
  });
}

// A chat brings its own composer once it has loaded, after the empty one.
for (const [where, back] of [['a chat', '/c/cA'], ['the answer that was being written', '/'], ['a chat that is gone', '/c/gone']]) {
  test(`the text outlives the reload in ${where}`, async ({ page }) => {
    await installHost(page);
    const chat = { ...S.emptyConversation('cA'), messages: [{ id: 'm1', role: 'user', content: 'Old question', created_at: AT }, { id: 'm2', role: 'assistant', content: 'Old answer', created_at: AT }] };
    let signedOut = false;
    // Later than /auth/me, as on a real network.
    await page.route('**/api/chats/cA', async r => { await new Promise(ok => setTimeout(ok, 300)); return r.fulfill(signedOut ? json({}, 401) : json(chat)); });
    await page.route('**/api/chats/gone', async r => { await new Promise(ok => setTimeout(ok, 300)); return r.fulfill(json({}, 404)); });
    await page.goto(back);
    const composer = page.locator('#composer-textarea');
    await expect(page.getByText('Conversation A')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await composer.fill('A long question');
    const over = /\/munin\/(api\/|auth\/me$)/;
    signedOut = true;
    await page.route(over, hostPage(401));
    await composer.press('Enter');
    await page.getByTestId('session-notice').getByRole('button', { name: 'Reload' }).click();
    await expect(page.getByTestId('access-page')).toBeVisible();
    signedOut = false;
    await page.unroute(over);
    if (back === '/') await page.evaluate(() => localStorage.setItem('munin.active_stream', JSON.stringify({ stream_id: 's', conversation_id: 'cA' })));
    await page.getByRole('button', { name: 'Reload' }).click();
    if (back !== '/c/gone') await expect(page.getByText('Old answer')).toBeVisible();
    await expect(composer).toHaveValue('A long question');
    await page.waitForLoadState('networkidle');
    await expect(composer).toHaveValue('A long question');
  });
}

test('somebody else signs in at the host: an open page does nothing in their name', async ({ page }) => {
  await installHost(page);
  const sent: string[] = [];
  page.on('request', r => { if (r.method() === 'POST') sent.push(r.url()); });
  await page.goto('/');
  await expect(page.getByText('Conversation A')).toBeVisible();
  await page.locator('#composer-textarea').fill('For my eyes only');
  await page.route(/\/auth\/me$/, r => r.fulfill(json({ ...ME, user: 'h-other', name: 'Somebody Else' })));
  await page.waitForTimeout(2100);      // it has just asked
  await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
  await page.locator('#composer-textarea').press('Enter').catch(() => {});      // it may be gone already
  await expect(page.getByRole('button', { name: /Somebody Else/ })).toBeVisible();
  await expect(page.locator('#composer-textarea')).toHaveValue('');
  expect(sent).toEqual([]);
});

test('the text left by one person is not shown to the next', async ({ page }) => {
  await installHost(page);
  await page.goto('/');
  await expect(page.getByText('Conversation A')).toBeVisible();
  await page.locator('#composer-textarea').fill('For my eyes only');
  await page.route(/\/auth\/me$/, hostPage(401));
  await page.route(/\/api\/chats(\?|$)/, hostPage(401));
  await page.getByRole('button', { name: 'Search chats' }).click();
  await page.keyboard.press('Escape');
  await page.getByTestId('session-notice').getByRole('button', { name: 'Reload' }).click();
  await expect(page.getByTestId('access-page')).toBeVisible();
  await page.route(/\/auth\/me$/, r => r.fulfill(json({ ...ME, user: 'h-other' })));
  await page.getByRole('button', { name: 'Reload' }).click();
  // The page draws an empty composer before /auth/me has said who this is, and only then
  // deletes or shows what was left. So the storage first, then the composer.
  await expect.poll(() => page.evaluate(() => JSON.stringify({ ...sessionStorage, ...localStorage }))).not.toContain('For my eyes only');
  await page.waitForLoadState('networkidle');
  await expect(page.locator('#composer-textarea')).toHaveValue('');
});

test('a request that the host refuses does not end a session that goes on', async ({ page }) => {
  await installHost(page);
  await page.goto('/');
  await expect(page.getByText('Conversation A')).toBeVisible();
  const seen = watch(page);
  await page.route(/\/api\/chats(\?|$)/, hostPage(403));
  await page.getByRole('button', { name: 'Search chats' }).click();
  await expect.poll(() => seen.checks).toBe(1);
  await expect(page.getByTestId('session-notice')).toHaveCount(0);
});

for (const [code, sentence] of [
  ['user_blocked', 'Your access has been blocked by an admin.'],
  ['unknown_user', 'You do not have access to Munin. Ask whoever runs this application.'],
]) {
  const refuse: Answer = r => r.fulfill(json({ error: { code, message: code === 'user_blocked' ? sentence : 'This user has not been registered with Munin.' } }, 403));
  test(`${code} has its own sentence, on the first load and later`, async ({ page }) => {
    await installHost(page);
    await page.goto('/');
    await expect(page.getByText('Conversation A')).toBeVisible();
    const composer = page.locator('#composer-textarea');
    await composer.fill('My text');
    await page.route(/\/munin\/(api\/|auth\/me$)/, refuse);
    await composer.press('Enter');
    await expect(page.getByTestId('blocked-notice')).toContainText(sentence);
    await expect(page.getByTestId('session-notice')).toHaveCount(0);
    await expect(composer).toHaveValue('My text');
    await page.goto('/');
    await expect(page.getByTestId('access-page')).toContainText(sentence);
    await expect(page.getByTestId('access-page')).not.toContainText('session');
  });
}

for (const theme of ['dark', 'light'] as const) {
  test(`what only a host application shows is readable, in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => { document.cookie = `munin_theme=${t}; Path=/munin/`; }, theme);
    const readable = async (root?: string) => {
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      const { failures } = await measureContrast(page, root ? { root } : {});
      expect(failures, formatFailures(failures)).toEqual([]);
    };
    await installAdmin(page);
    await page.goto('/?admin=users');
    await expect(page.getByRole('row', { name: /Bob Test/ }).getByText('Blocked')).toBeVisible();
    await readable();
    await page.goto('/c/cA#general');
    await expect(page.getByRole('region', { name: 'Account' })).toBeVisible();
    await readable();
    await page.getByRole('button', { name: 'Back to chat' }).click();
    await page.route(/\/munin\/(api\/|auth\/me$)/, hostPage(401));
    await page.getByTestId('composer-textarea').fill('x');
    await page.getByTestId('composer-send').click();
    await expect(page.getByTestId('session-notice')).toBeVisible();
    await readable('[data-testid="session-notice"]');
    await page.goto('/');
    await expect(page.getByTestId('access-page')).toBeVisible();
    await readable();
  });
}

// ── In a frame ──

test('in a frame without rights, each refused button says so', async ({ page, context }) => {
  await context.addInitScript(() => {
    // The test browser has no microphone. What it says about one follows the policy.
    const policy = (document as unknown as { featurePolicy: { allowsFeature(name: string): boolean } }).featurePolicy;
    navigator.mediaDevices.getUserMedia = async () => {
      if (!policy.allowsFeature('microphone')) throw new DOMException('Permission denied', 'NotAllowedError');
      return new AudioContext().createMediaStreamDestination().stream;
    };
  });
  const mocks = await installHost(page);
  mocks.chatScript = [ev.conversation('conv-e2e'), ev.routing('chat'), ...tokens('An answer.'), ev.done()];
  await page.route('**/api/voice/status', r => r.fulfill(json({ enabled: true, call_mode: true, voices: {} })));
  await page.route('**/munin/host-page', r => r.fulfill({
    contentType: 'text/html',
    headers: { 'Permissions-Policy': 'microphone=(), clipboard-write=(), fullscreen=()' },
    body: '<!doctype html><title>Host</title><iframe src="/munin/" style="width:1200px;height:700px"></iframe>',
  }));
  await page.goto('/munin/host-page');
  const munin = page.frameLocator('iframe');
  await munin.getByRole('button', { name: /dictat/i }).first().click();
  await expect(munin.getByText(/Microphone access was denied\..*open Munin on its own/)).toBeVisible();
  await munin.getByTestId('composer-textarea').fill('hello');
  await munin.getByTestId('composer-send').click();
  await expect(munin.getByText('An answer.')).toBeVisible();
  await munin.getByRole('button', { name: 'Copy reply' }).click();
  await expect(munin.getByText("Couldn't copy")).toBeVisible();
  await munin.getByRole('button', { name: /voice call/i }).first().click();
  await expect(munin.getByText(/to talk to Munin\..*open Munin on its own/)).toBeVisible();
});

test('the session ends in a frame: only the frame is loaded again', async ({ page }) => {
  await installHost(page);
  await page.route('**/munin/host-page', r => r.fulfill({
    contentType: 'text/html', body: '<!doctype html><title>Host</title><iframe src="/munin/" style="width:1200px;height:700px"></iframe>',
  }));
  await page.goto('/munin/host-page');
  const munin = page.frameLocator('iframe');
  await expect(munin.getByText('Conversation A')).toBeVisible();
  const seen = watch(page);
  await munin.getByTestId('composer-textarea').fill('kept');
  await page.route(/\/munin\/(api\/|auth\/me$)/, hostPage(401));
  await munin.getByTestId('composer-send').click();
  await munin.getByTestId('session-notice').getByRole('button', { name: 'Reload' }).click();
  await expect(munin.getByTestId('access-page')).toBeVisible();
  expect(seen.loads).toBe(0);
  expect(appPathOf(page.url())).toBe('/host-page');
});
