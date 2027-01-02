import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { installJobsMocks } from './fixtures/jobs';
import { ALL_PACKS, packsOfPage } from './fixtures/packs';
import * as S from './fixtures/scenarios';

// What the page leaves out in an installation without the corpus or the science pack
// (docs/adr/0015-packs.md, E6), and what stays. fixtures/test.ts fails every test here
// whose page asks for, or links to, an address that answers `pack_off`.

const NO_PAGE = 'This installation has no shared paper collection, so there is no Knowledge page.';
const TAGS = { topics: [{ slug: 'nmr', label: 'NMR', paper_count: 3 }], groups: [], contributors: [], contributor_count: 0 };
const MAP = { generated_at: '', paper_count: 3, cluster_count: 0, points: [], clusters: [] };
const DOI_LINK = '/paper/10.1000%2Fsample(1)/pdf';
const AT = '2027-01-01T10:00:00+00:00';

async function install(page: Page, packs: string[] | null) {
  await installMocks(page, { packs, conversations: [S.conversationSummary('cA', 'Conversation A')] });
  await installJobsMocks(page);
  await page.route('**/api/chats/cA', r => r.fulfill({ json: { ...S.emptyConversation('cA'), messages: [
    { id: 'm1', role: 'user', content: 'Which paper?', created_at: AT },
    { id: 'm2', role: 'assistant', created_at: AT, content: `[The file](<${DOI_LINK}>) and [a page](https://example.org/x).`,
      tool_calls: [{ id: 't1', name: 'paper_search', arguments: { query: 'nmr' }, result: { papers: [{ title: 'An old paper', doi: '10.1000/sample(1)' }] } }] },
  ] } }));
  if (packs && !packs.includes('corpus')) return;
  await page.route('**/api/tags', r => r.fulfill({ json: TAGS }));
  await page.route('**/api/embedding_map', r => r.fulfill({ json: MAP }));
}

/** Everything that leads to the collection, wherever it is. Hidden ones count too. */
async function expectCorpus(page: Page, there: boolean, own: boolean, sources = there) {
  const links = page.getByRole('link', { includeHidden: true });
  const count = async (name: string) => links.filter({ hasText: new RegExp(`^${name}$`) }).count();
  await expect.poll(() => count('Knowledge')).toBe(there ? 2 : 0);      // header and sidebar
  for (const name of ['Search papers', 'Upload']) expect(await count(name), name).toBe(there && own ? 1 : 0);
  expect(await count('Docs')).toBe(own ? 1 : 0);
  await expect(page.getByRole('button', { name: 'Sources' })).toHaveCount(sources ? 1 : 0);
}

const openAccountMenu = (page: Page) => page.getByRole('button', { name: /E2E Tester/ }).first().click();

for (const [name, packs] of [['both packs', ALL_PACKS], ['science only', ['science']], ['corpus only', ['corpus']], ['no pack', []]] as [string, string[]][]) {
  const corpus = packs.includes('corpus');
  test.describe(name, () => {
    test('the chat shows what is there, and nothing that leads nowhere', async ({ page, appBase }) => {
      await install(page, packs);
      await page.goto('/');
      await expect(page.getByText('Conversation A')).toBeVisible();
      await expectCorpus(page, corpus, appBase === '/');
      await expect(page.getByRole('link', { name: 'Compute' })).toBeVisible();

      const hint = page.getByTestId('composer-hint');
      await expect(hint).toHaveText(corpus ? 'Type # to choose which sources Munin searches, or / for a mode.' : 'Type / for a mode.');
      const composer = page.getByTestId('composer-textarea');
      await composer.fill('#n');
      await expect(page.getByRole('button', { name: /NMR/ })).toHaveCount(corpus ? 1 : 0);
      await composer.fill('');

      await page.getByTestId('composer-attach').click();
      const menu = page.getByRole('menu', { name: 'Attach' });
      await expect(menu.getByRole('menuitem')).toHaveText(['Upload file', 'Upload image', ...(corpus ? [/Choose sources/] : [])]);
      await expect(menu.getByTestId('attach-deep-research')).toBeEnabled();
      await page.keyboard.press('Escape');

      await page.getByTestId('mode-chip').click();
      await expect(page.getByRole('menuitemradio', { name: /^Research/ }))
        .toContainText(packs.length ? 'Literature search, paper analysis, citations' : 'Web search, reading and comparing sources');
      await page.keyboard.press('Escape');

      await openAccountMenu(page);
      const account = page.getByRole('menuitem', { includeHidden: true });
      await expect(account.filter({ hasText: /^Settings$/ })).toHaveCount(1);
      await expect(account.filter({ hasText: /^Knowledge$/ })).toHaveCount(corpus ? 1 : 0);
      await expect(account.filter({ hasText: /^(Search papers|Upload)$/ })).toHaveCount(corpus && appBase === '/' ? 2 : 0);
      await page.getByRole('menuitem', { name: 'Settings' }).click();
      await page.getByRole('tab', { name: 'Documents' }).click();
      await expect(page.getByRole('heading', { name: 'Your documents' })).toBeVisible();
    });

    test('a saved chat opens, and its paper link leads to the paper', async ({ page, appBase }) => {
      await install(page, packs);
      await page.goto('/c/cA');
      const link = page.getByRole('link', { name: 'The file' });
      await expect(link).toHaveAttribute('href', corpus ? appBase.slice(0, -1) + DOI_LINK : 'https://doi.org/10.1000/sample(1)');
      await expect(page.getByRole('link', { name: 'a page' })).toHaveAttribute('href', 'https://example.org/x');
      await page.getByTestId('activity-line').click();
      await expect(page.getByText('An old paper')).toBeVisible();
    });

    test('/knowledge', async ({ page, appBase }) => {
      await install(page, packs);
      await page.goto('/knowledge');
      if (corpus) {
        await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
        await expect(page).toHaveURL(/\/knowledge$/);
        return;
      }
      await expect(page.getByRole('status').getByText(NO_PAGE)).toBeVisible();
      await expect(page.getByTestId('composer-textarea')).toBeVisible();
      await expect(page).toHaveURL(new RegExp(`:\\d+${appBase}$`));
      // Also one level down, and from a chat that is open, which then stays.
      await page.goto('/knowledge/group/lab');
      await expect(page.getByText(NO_PAGE)).toBeVisible();
      await page.getByText('Conversation A').click();
      await expect(page.getByText('Which paper?')).toBeVisible();
      await page.evaluate(() => { history.pushState(null, '', location.href.replace(/c\/cA$/, 'knowledge')); dispatchEvent(new PopStateEvent('popstate')); });
      await expect(page).toHaveURL(/\/c\/cA$/);
      await expect(page.getByText('Which paper?')).toBeVisible();
    });

    test('/demo', async ({ page, appBase }) => {
      await install(page, packs);
      await page.goto('/demo');
      if (corpus) {
        await expect(page.getByTestId('demo-deck')).toBeVisible();
        await expect(page).toHaveURL(/\/demo$/);
        return;
      }
      await expect(page.getByRole('status').getByText('This installation has no shared paper collection, so there are no slides.')).toBeVisible();
      await expect(page.getByTestId('composer-textarea')).toBeVisible();
      await expect(page.getByTestId(/^demo-/)).toHaveCount(0);
      await expect(page).toHaveURL(new RegExp(`:\\d+${appBase}$`));
    });

    test('the Compute page', async ({ page, appBase }) => {
      await install(page, packs);
      await page.goto('/compute');
      await expect(page.getByRole('heading', { name: 'Compute' })).toBeVisible();
      const nav = page.getByRole('banner').getByRole('link');
      await expect(nav.filter({ hasText: /^Knowledge$/ })).toHaveCount(corpus ? 1 : 0);
      await expect(nav.filter({ hasText: /^(Search papers|Upload)$/ })).toHaveCount(corpus && appBase === '/' ? 2 : 0);
    });

    test('on a phone', async ({ page }) => {
      await page.setViewportSize({ width: 390, height: 844 });
      await install(page, packs);
      await page.goto('/');
      await expect(page.getByTestId('composer-hint')).toContainText(corpus ? '#' : 'Type / for');
      await page.getByTestId('phone-more').click();
      await expect(page.getByRole('menuitemcheckbox', { name: 'Sources' })).toHaveCount(corpus ? 1 : 0);
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Show sidebar' }).click();
      await expect(page.getByText('Conversation A')).toBeVisible();
      await expect(page.getByRole('link', { name: 'Knowledge' })).toHaveCount(corpus ? 1 : 0);
    });
  });
}

// ── Before the answer, and without one ──

test('with both packs nothing that is on the page goes away when the answer comes', async ({ page }) => {
  await install(page, ALL_PACKS);
  let answer = () => {};
  await page.route('**/api/system', async r => { await new Promise<void>(ok => { answer = ok; }); await r.fallback(); });
  await page.goto('/c/cA');
  await expect(page.getByText('Conversation A')).toBeVisible();
  await expect(page.getByRole('link', { name: 'The file' })).toBeVisible();
  await page.waitForTimeout(500);      // what the chat itself still draws
  await page.evaluate(() => {
    const gone: string[] = [];
    Object.assign(window, { gone });
    // The links of an answer are made anew each time it is drawn, which nobody sees: the
    // text is there again before the browser paints. Gone is what is missing then.
    new MutationObserver(all => all.forEach(m => m.removedNodes.forEach(n => {
      if (!document.body.textContent!.includes(n.textContent ?? '')) gone.push(n.textContent ?? '');
    })))
      .observe(document.body, { childList: true, subtree: true });
  });
  const shown = await page.getByRole('link').allInnerTexts();
  expect(shown).toContain('Knowledge');
  answer();
  await expect(page.getByRole('button', { name: 'Sources' })).toBeVisible();
  expect(await page.getByRole('link').allInnerTexts()).toEqual(shown);
  expect(await page.evaluate(() => (window as unknown as { gone: string[] }).gone)).toEqual([]);
});

test('without the corpus: until the answer comes the page shows all, and asks for nothing of it', async ({ page }) => {
  await install(page, []);
  // The page waits a second, which a busy machine can use up before the first look.
  await page.clock.install();
  await page.clock.pauseAt(Date.now() + 60_000);
  let answer = () => {};
  await page.route('**/api/system', async r => { await new Promise<void>(ok => { answer = ok; }); await r.fallback(); });
  await page.goto('/knowledge');
  await expect(page.getByText('Loading knowledge base...')).toBeVisible();
  await expect(page.getByRole('banner').getByText('Knowledge', { exact: true })).toBeVisible();
  answer();
  await expect(page.getByText(NO_PAGE)).toBeVisible();
  await expect(page.getByRole('link', { name: 'Knowledge' })).toHaveCount(0);
});

// The first answer says nothing of packs, so the page does ask for the tags once. From the
// second one on it is as if the first had said it, without a click or a reload.
for (const [what, first] of [
  ['no answer', { status: 502, body: 'down' }],
  ['facts the gateway saved before there were packs', { json: { backbone: { display: 'E2E model' }, available: true, stale: true } }],
] as const) {
  test(`without the corpus: ${what} first`, async ({ page, appBase }) => {
    await install(page, null);
    let asked = 0;
    await page.route('**/api/system', r => r.fulfill(asked++ ? { json: { packs: [] } } : first));
    await page.route('**/api/tags', r => r.fulfill({ status: 404, json: { detail: { error: { code: 'pack_off' } } } }));
    await page.goto('/');
    await expectCorpus(page, true, appBase === '/', false);
    await expectCorpus(page, false, appBase === '/');
    packsOfPage.set(page, []);      // from here on, and for the links at the end
    await expect(page.getByTestId('composer-hint')).toHaveText('Type / for a mode.');
    expect(asked).toBe(2);
  });
}

test('with both packs and no answer at all, the collection is there after a moment', async ({ page }) => {
  await install(page, ALL_PACKS);
  await page.route('**/api/system', () => {});
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Sources' })).toBeVisible({ timeout: 4000 });
});

for (const [what, set] of [
  ['a server from before there were packs', async (page: Page) => install(page, null)],
  ['a server that cannot say', async (page: Page) => { await install(page, null); await page.route('**/api/system', r => r.fulfill({ status: 502, body: 'down' })); }],
  ['a gateway that has never reached its backend', async (page: Page) => { await install(page, null); await page.route('**/api/system', r => r.fulfill({ json: { available: false, stale: true } })); }],
] as const) {
  test(`${what}: everything is shown`, async ({ page, appBase }) => {
    await set(page);
    await page.goto('/');
    await expect(page.getByText('Conversation A')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Sources' })).toBeVisible();
    await expectCorpus(page, true, appBase === '/');
    await page.goto('/knowledge');
    await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
  });
}
