import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { formatFailures, measureContrast } from './fixtures/contrast';
import * as S from './fixtures/scenarios';

// Blocking a user (ADR 0016): the admin's side in the Users tab, and what the
// blocked user sees in a page that is already open. Set MUNIN_SHOTS to a folder
// to keep pictures of each state.

const REFUSAL = { error: { code: 'user_blocked', message: 'Your access has been blocked by an admin.' } };
const PHONE = { width: 390, height: 844 };
const AT = '2026-12-31T10:00:00+00:00';

async function shot(page: Page, name: string) {
  const dir = process.env.MUNIN_SHOTS;
  if (dir) await page.screenshot({ path: `${dir}/${test.info().project.name}-${name}.png` });
}

async function expectReadable(page: Page, root?: string) {
  const { failures } = await measureContrast(page, root ? { root } : {});
  expect(failures, formatFailures(failures)).toEqual([]);
}

async function installAdmin(page: Page, waiting: string[]) {
  await installMocks(page);
  const user = (id: number, first: string) => ({
    id, first_name: first, last_name: 'Test', name: `${first} Test`, role: 'user', group: null, groups: [],
    username: null, primary_email: `${first.toLowerCase()}@test.local`, emails: [`${first.toLowerCase()}@test.local`],
    created_at: AT, updated_at: AT,
  });
  const blocks: Record<string, unknown> = { u2: { blocked: true, reason: 'left the group', by: 'admin@test.local', at: AT } };
  await page.route('**/api/usage/me', (r) => r.fulfill({ json: { ...S.USAGE, is_admin: true } }));
  await page.route('**/admin/users', (r) => r.fulfill({ json: { users: [user(1, 'Ada'), user(2, 'Bob')] } }));
  await page.route('**/admin/groups', (r) => r.fulfill({ json: { groups: [] } }));
  await page.route('**/api/admin/api-access', (r) => r.fulfill({ json: { month: '2026-12', users: {} } }));
  await page.route('**/api/admin/api-access/u*', (r) => r.fulfill({ json: {
    user_key: 'u1', month: '2026-12', disabled: false, limit_mode: 'default', unlimited: false, base_limit: 2_000_000,
    default_limit: 2_000_000, granted: 0, limit: 2_000_000, used: 0, remaining: 2_000_000, reset_at: null, note: '',
    active_keys: 1, ledger: [],
  } }));
  await page.route('**/api/admin/user-blocks', (r) => r.fulfill({ json: { users: blocks } }));
  await page.route('**/api/admin/user-blocks/*', (r) => {
    const key = new URL(r.request().url()).pathname.split('/').pop()!;
    const { blocked, reason } = r.request().postDataJSON() as { blocked: boolean; reason?: string };
    const entry = { blocked, reason: reason ?? '', by: 'admin@test.local', at: AT };
    if (blocked) blocks[key] = entry;
    else delete blocks[key];
    return r.fulfill({ json: { user_key: key, ...entry, confirmed: waiting.length === 0, waiting } });
  });
}

for (const [label, size] of [['desktop', { width: 1280, height: 800 }], ['phone', PHONE]] as const) {
  test(`an admin blocks a user, with the keyboard, on a ${label}`, async ({ page, appBase }) => {
    test.skip(appBase !== '/', 'embedded.spec.ts has the list of a host application');
    await page.setViewportSize(size);
    await installAdmin(page, ['backend']);
    await page.goto('/?admin=users');
    const mark = page.getByRole('row', { name: /Bob/ }).getByText('Blocked');
    await expect(mark).toBeInViewport({ ratio: 1 });
    await shot(page, `list-${label}`);

    await page.getByRole('row', { name: /Ada/ }).getByRole('button', { name: 'Edit' }).click();
    const section = page.getByRole('region', { name: 'Access to Munin' });
    await expect(page.getByRole('region', { name: 'API access' }).getByText('Monthly limit')).toBeVisible();
    await section.getByRole('button', { name: 'Block access' }).focus();
    await page.keyboard.press('Enter');
    const ask = page.getByRole('alertdialog', { name: 'Block Ada Test?' });
    await expect(ask).toBeVisible();
    await expectReadable(page, '[role="alertdialog"]');
    await page.keyboard.type('shared a key');
    await shot(page, `confirm-${label}`);
    await page.keyboard.press('Enter');

    await expect(ask).toBeHidden();
    await expect(section.getByRole('status')).toHaveText('Access is closed. Munin is still stopping running work.');
    await expect(section.getByRole('button', { name: 'Unblock' })).toBeFocused();
    await expectReadable(page, '[role="dialog"]');
    await shot(page, `blocked-${label}`);
    // Nothing in the dialog is wider than the phone.
    expect(await page.getByRole('dialog').evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
  });

  test(`a user blocked while the page is open sees one notice and keeps the message, on a ${label}`, async ({ page }) => {
    await page.setViewportSize(size);
    await installMocks(page, { conversations: [S.conversationSummary('cA', 'Conversation A')] });
    await page.goto('/');
    const composer = page.locator('#composer-textarea');
    await composer.fill('A message that took long to write');
    // From now on the gateway refuses everything.
    await page.route(/\/api\//, (r) => r.fulfill({ status: 403, json: REFUSAL }));
    await composer.press('Enter');

    const notice = page.getByTestId('blocked-notice');
    await expect(notice).toContainText('Your access has been blocked by an admin.');
    await expect(composer).toHaveValue('A message that took long to write');
    await expect(page.getByRole('alert')).toHaveCount(1);
    await expect(page.getByText(/cut off|interrupted/)).toHaveCount(0);
    await expectReadable(page, '[data-testid="blocked-notice"]');
    await shot(page, `notice-${label}`);
  });
}

// What the live site does: the block ends the session, so Caddy sends every later
// request to the login page, which fetch sees as a network error. Only /auth/me
// still answers, with the reason.
test('a user blocked during an answer sees one notice, not a pile of errors', async ({ page }) => {
  await page.clock.install();
  await installMocks(page, { conversations: [S.conversationSummary('cA', 'Conversation A')] });
  await page.goto('/');
  await expect(page.getByText('Conversation A')).toBeVisible();
  let resumes = 0;
  await page.route(/\/api\//, (r) => {
    if (r.request().method() === 'POST' && r.request().url().endsWith('/chat/completions')) {
      return r.fulfill({ status: 200, contentType: 'text/event-stream', body:
        'event: conversation\ndata: {"id":"cA","stream_id":"s1"}\n\nevent: token\ndata: {"content":"Half an answer"}\n\n' });
    }
    if (r.request().url().includes('/resume')) resumes += 1;
    return r.abort();
  });
  await page.route(/\/auth\/me$/, (r) => r.fulfill({ status: 403, json: REFUSAL }));
  const composer = page.locator('#composer-textarea');
  await composer.fill('A question');
  await composer.press('Enter');

  await expect(page.getByTestId('blocked-notice')).toContainText('Your access has been blocked by an admin.');
  await expect(page.getByText('Half an answer')).toBeVisible();
  await composer.fill('The next question');
  // Long enough for the polls and, before the fix, for every reconnect.
  await page.clock.runFor(70_000);
  expect(resumes).toBeLessThan(2);
  await expect(page.getByRole('alert')).toHaveCount(1);
  await expect(page.getByTestId('session-notice')).toHaveCount(0);
  await expect(page.getByText(/Lost connection|Could not load/)).toHaveCount(0);
  await expect(composer).toHaveValue('The next question');
});
