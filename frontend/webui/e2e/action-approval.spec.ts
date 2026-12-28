import { test, expect, type Page } from '@playwright/test';
import { installMocks } from './fixtures/mock';
import { ev, buildSSE, type SseEvent } from './fixtures/sse';
import * as S from './fixtures/scenarios';
import { formatFailures, measureContrast } from './fixtures/contrast';
import { expectProjectTheme } from './fixtures/theme';

// Calls that change something outside Munin: the card under the answer, and
// what happens after Approve and Reject. The server is a small fake that keeps
// the rows, so a reload sees what a real one would.

const CID = 'conv-act';
const HOSTILE = '<img src=x onerror="window.pwned=1"> **bold** [here](https://evil.example)';

type Row = Record<string, unknown> & { id: string; status: string };

function row(id: string, over: Record<string, unknown> = {}): Row {
  return {
    id, message_id: 'm-answer', tool_call_id: `tc-${id}`, tool: 'update_stock', status: 'pending',
    target: `Stock list, part ${id}`, old_text: '3', new_text: '5', arguments_text: `{\n  "part_no": "${id}",\n  "count": 5\n}`,
    result_text: null, error: null, created_at: '2026-12-28T10:00:00Z', expires_at: '2026-12-29T10:00:00Z',
    decided_at: null, finished_at: null, ...over,
  };
}

interface Fake {
  rows: Row[];
  poll: boolean;
  told: boolean;
  posts: string[];
  refuse: { code: string; message: string } | null;
  /** The approved action ends; the server tells the model and starts a turn. */
  finish: (id: string, over?: Record<string, unknown>) => void;
}

const REPLY = 'The stock is now 5.';

async function installActions(page: Page, rows: Row[], start: Partial<Fake> = {}): Promise<Fake> {
  const script: SseEvent[] = [
    ev.conversation(CID),
    ev.toolCall('update_stock', { part_no: 'A' }, 'tc-A'),
    ev.toolResult('tc-A', { status: 'awaiting_action_approval', message: 'Not run.' }),
    ev.token('Asked for your approval to run update_stock.'),
    { event: 'action_pending', data: { actions: rows } },
    { event: 'done', data: { finish_reason: 'action_approval', message_ids: { user: 'm-user', assistant: 'm-answer' }, narration_in_log: true } },
  ];
  await installMocks(page, { chatScript: script });
  const fake: Fake = {
    rows, poll: false, told: false, posts: [], refuse: null, ...start,
    finish: (id, over = {}) => {
      Object.assign(fake.rows.find(r => r.id === id)!, { status: 'done', result_text: '{\n  "version": 4\n}' }, over);
      fake.poll = false;
      fake.told = !fake.rows.some(r => r.status === 'pending');
    },
  };
  const list = () => ({ actions: fake.rows, poll: fake.poll });
  await page.route(`**/api/chats/${CID}`, route => route.fulfill({ json: {
    ...S.emptyConversation(CID), title: 'Stock',
    messages: [
      { id: 'm-user', role: 'user', content: 'Set the stock to 5', created_at: '' },
      { id: 'm-answer', role: 'assistant', content: 'Asked for your approval to run update_stock.', created_at: '' },
      ...(fake.told ? [{ id: 'm-result', role: 'user', content: '[From Munin, not typed by the user]', created_at: '', tool_calls: [{ id: 'tc-A', name: 'update_stock', arguments: {}, result: {} }] }] : []),
    ],
    active_stream: fake.told ? { stream_id: 's-next', done: false, last_seq: 1 } : null,
    actions: fake.rows, actions_poll: fake.poll,
  } }));
  await page.route(`**/api/chats/${CID}/actions`, route => route.fulfill({ json: list() }));
  await page.route(`**/api/chats/${CID}/actions/*/*`, route => {
    const [id, what] = new URL(route.request().url()).pathname.split('/').slice(-2);
    fake.posts.push(`${what} ${id}`);
    if (fake.refuse) return route.fulfill({ status: 409, json: { detail: { error: fake.refuse } } });
    const target = fake.rows.find(r => r.id === id)!;
    if (what === 'reject') target.status = 'rejected';
    else { target.status = 'running'; fake.poll = true; }
    return route.fulfill({ status: what === 'approve' ? 202 : 200, json: list() });
  });
  await page.route('**/api/chat/completions/resume*', route => route.fulfill({
    contentType: 'text/event-stream',
    body: buildSSE([ev.conversation(CID, { stream_id: 's-next', is_new: false }), ev.token(REPLY),
      { event: 'done', data: { finish_reason: 'stop', message_ids: { assistant: 'm-next' } } }]),
  }));
  return fake;
}

const card = (page: Page, id = 'A') => page.getByTestId('action-card').filter({ hasText: `part ${id}` });
const status = (page: Page, id = 'A') => card(page, id).getByTestId('action-status');

test('ask, approve, and the model goes on with the outcome', async ({ page }) => {
  const fake = await installActions(page, [row('A')]);
  await page.goto('/');
  await page.getByTestId('composer-textarea').fill('Set the stock to 5');
  await page.getByTestId('composer-send').click();

  await expect(card(page)).toContainText('Approve this action?');
  await expect(card(page)).toContainText('"count": 5');
  await expect(page.getByTestId('activity-line')).toHaveText('Asked for approval');

  await card(page).getByRole('button', { name: 'Approve' }).dblclick();
  await expect(status(page)).toHaveText('Running...');
  expect(fake.posts).toEqual(['approve A']);

  // The composer keeps the draft and waits.
  await page.getByTestId('composer-textarea').fill('and part B?');
  await page.getByTestId('composer-textarea').press('Enter');
  await expect(page.getByTestId('composer-send')).toBeDisabled();
  await expect(page.getByTestId('action-running')).toHaveText('Wait until the action has finished.');
  await expect(page.getByTestId('composer-textarea')).toHaveValue('and part B?');

  fake.finish('A');
  await expect(page.getByText(REPLY)).toBeVisible();
  await expect(status(page)).toHaveText('Done.');
  await expect(page.getByTestId('action-result-message')).toHaveText('Munin was told the outcome: update_stock');
  await expect(page.getByText('not typed by the user')).toHaveCount(0);
  await expect(page.getByTestId('composer-send')).toBeEnabled();
  await card(page).getByRole('button', { name: 'Show result' }).click();
  await expect(card(page)).toContainText('"version": 4');
});

test('reject with the keyboard, then write what to do instead', async ({ page }) => {
  const fake = await installActions(page, [row('A')]);
  await page.goto(`/c/${CID}`);
  await card(page).getByRole('button', { name: 'Reject' }).focus();
  await page.keyboard.press('Enter');
  await expect(status(page)).toHaveText('Rejected.');
  await expect(page.getByTestId('composer-textarea')).toBeFocused();
  expect(fake.posts).toEqual(['reject A']);
});

test('two actions need two decisions', async ({ page }) => {
  const fake = await installActions(page, [row('A'), row('B')]);
  await page.goto(`/c/${CID}`);
  await expect(status(page, 'A')).toHaveText('Munin continues when you have decided on all of them.');
  await card(page, 'A').getByRole('button', { name: 'Approve' }).click();
  await expect(status(page, 'A')).toHaveText('Running...');
  await expect(card(page, 'B').getByRole('button', { name: 'Approve' })).toBeDisabled();
  fake.finish('A');
  await expect(status(page, 'A')).toHaveText('Done.');
  await expect(page.getByText(REPLY)).toHaveCount(0);

  await card(page, 'B').getByRole('button', { name: 'Approve' }).click();
  await expect(status(page, 'B')).toHaveText('Running...');
  fake.finish('B');
  await expect(page.getByText(REPLY)).toBeVisible();
  expect(fake.posts).toEqual(['approve A', 'approve B']);
});

test('a reload keeps a waiting card and follows a running one', async ({ page }) => {
  const fake = await installActions(page, [row('A')]);
  await page.goto(`/c/${CID}`);
  await expect(card(page).getByRole('button', { name: 'Approve' })).toBeEnabled();
  await page.reload();
  await card(page).getByRole('button', { name: 'Approve' }).click();
  await expect(status(page)).toHaveText('Running...');
  await page.reload();
  await expect(status(page)).toHaveText('Running...');
  await expect(card(page).getByRole('button')).toHaveCount(0);
  fake.finish('A');
  await expect(page.getByText(REPLY)).toBeVisible();
  expect(fake.posts).toEqual(['approve A']);
});

test('expired, changed and refused are said on the card', async ({ page }) => {
  const fake = await installActions(page, [row('A')]);
  await page.goto(`/c/${CID}`);
  await expect(card(page).getByRole('button', { name: 'Approve' })).toBeEnabled();
  fake.refuse = { code: 'tool_unavailable', message: 'The tool is not installed any more.' };
  await card(page).getByRole('button', { name: 'Approve' }).click();
  await expect(card(page).getByRole('alert')).toHaveText('The tool is not installed any more.');

  fake.refuse = { code: 'not_pending', message: 'Already decided.' };
  fake.rows[0].status = 'expired';
  await card(page).getByRole('button', { name: 'Approve' }).click();
  await expect(status(page)).toHaveText('Expired, not run. Write a message to go on.');
  await expect(card(page).getByRole('alert')).toHaveCount(0);

  Object.assign(fake.rows[0], { status: 'changed', error: 'It changed.', result_text: '{\n  "old": 4\n}' });
  await page.reload();
  await expect(status(page)).toHaveText('Not run: it changed since you were asked.');
  await expect(card(page)).toContainText('"old": 4');
});

test('markup in the values stays plain text', async ({ page }) => {
  await installActions(page, [row('A', { target: `part A ${HOSTILE}`, old_text: HOSTILE, new_text: HOSTILE, arguments_text: HOSTILE })]);
  await page.goto(`/c/${CID}`);
  await expect(card(page).getByText(HOSTILE)).toHaveCount(4);
  await expect(card(page).locator('img, a, strong')).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { pwned?: number }).pwned)).toBeUndefined();
});

test('readable in this theme, in every state', async ({ page }, info) => {
  const states = ['pending', 'running', 'done', 'failed', 'changed', 'unknown', 'rejected', 'expired', 'withdrawn'];
  // One chat cannot be polled and waiting at once; poll off keeps the buttons on.
  await installActions(page, states.map((s, i) => row(`P${i}`, { status: s, old_text: i ? '3' : null, error: s === 'failed' ? 'The part does not exist.' : null, result_text: s === 'done' || s === 'changed' ? '{}' : null })));
  await page.setViewportSize({ width: 1440, height: 4000 });
  await page.goto(`/c/${CID}`);
  await expectProjectTheme(page, info);
  await expect(page.getByTestId('action-card')).toHaveCount(states.length);
  const report = await measureContrast(page);
  expect(report.checked).toBeGreaterThan(60);
  expect(report.failures, formatFailures(report.failures)).toEqual([]);
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test('long values stay inside the card and can be scrolled', async ({ page }) => {
    const fake = await installActions(page, [row('A', { old_text: 'x'.repeat(5000), new_text: 'line\n'.repeat(200) })]);
    await page.goto(`/c/${CID}`);
    const box = (await card(page).boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    const value = card(page).getByRole('region', { name: 'After' });
    expect((await value.boundingBox())!.height).toBeLessThan(250);
    await expect(value).toHaveAttribute('tabindex', '0');
    await expect(card(page).getByText(/Scroll inside the box/)).toHaveCount(2);
    for (const name of ['Approve', 'Reject']) {
      const b = (await card(page).getByRole('button', { name }).boundingBox())!;
      expect(b.height).toBeGreaterThanOrEqual(36);
    }
    await page.screenshot({ path: test.info().outputPath('phone.png') });
    await card(page).getByRole('button', { name: 'Approve' }).tap();
    await expect(status(page)).toHaveText('Running...');
    expect(fake.posts).toEqual(['approve A']);
  });
});
