import type { Locator, Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { installJobsMocks } from './fixtures/jobs';
import { conversationSummary } from './fixtures/scenarios';
import { ev, tokens } from './fixtures/sse';

// A phone, as a phone: touch, a mobile viewport, and taps instead of clicks.
// What a real phone showed (2026-12-22): other pages were out of reach from the
// chat, a form field zoomed the page in on iOS, and the side panels closed from
// a target smaller than a fingertip.
test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, serviceWorkers: 'block' });

const script = () => [
  ev.conversation('conv-e2e'), ev.routing('code'),
  ev.artifactCreated({ id: 'a-py', title: 'analysis.py', content_type: 'text/x-python', language: 'python', source: 'model_written' }),
  ...tokens('Here is the analysis.'),
  ev.done(),
];

async function send(page: Page) {
  await page.getByTestId('composer-textarea').fill('Run it');
  await page.getByTestId('composer-send').tap();
  await expect(page.getByTestId('composer-send')).toBeVisible();
  await expect(page.getByTestId('preview-ready')).toBeVisible();
}

const fontPx = (page: Page, name: string) =>
  page.getByRole('textbox', { name }).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));

test.describe('on a phone', () => {
  test('the drawer reaches Knowledge in one tap, beside Compute', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    const drawer = page.locator('aside').first();
    // Not only behind the account button, which does not look like a menu.
    const knowledge = drawer.getByRole('link', { name: 'Knowledge', exact: true });
    await expect(knowledge).toBeVisible();
    expect((await knowledge.boundingBox())?.height).toBeGreaterThanOrEqual(40);
    await knowledge.tap();
    await expect(page).toHaveURL(/\/knowledge$/);
    await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
  });

  // iOS zooms the page in on a field under 16px and leaves it zoomed.
  test('form fields are at least 16px, so iOS does not zoom in on them', async ({ page, appBase }) => {
    await installMocks(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByRole('button', { name: 'Search chats' }).tap();
    expect(await fontPx(page, 'Search conversations')).toBeGreaterThanOrEqual(16);
    await page.keyboard.press('Escape');

    if (appBase !== '/') return;    // no name to change
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Settings' }).tap();
    expect(await fontPx(page, 'Full name')).toBeGreaterThanOrEqual(16);
  });

  test('the header names Settings on Settings, not the chat behind it', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Settings' }).tap();
    await expect(page.getByTestId('phone-title')).toHaveText('Settings');
  });

  test('the full-screen panels close and go back from 44px targets', async ({ page }) => {
    await page.route('**/api/tags', (r) => r.fulfill({ json: { topics: [{ tag: 'biology', count: 3 }], groups: [], contributors: [], contributor_count: 0 } }));
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByTestId('preview-ready').getByRole('button', { name: 'Open' }).tap();
    const panel = page.getByTestId('artifact-panel');
    for (const name of ['Back to artifact list', 'Chat']) {
      const box = await panel.getByRole('button', { name, exact: true }).boundingBox();
      expect(box?.width, name).toBeGreaterThanOrEqual(44);
      expect(box?.height, name).toBeGreaterThanOrEqual(44);
    }
    await panel.getByRole('button', { name: 'Chat', exact: true }).tap();
    await expect(panel).toBeHidden();

    await page.getByRole('button', { name: 'Chat options' }).tap();
    await page.getByRole('menuitemcheckbox', { name: /Sources/ }).tap();
    const close = page.getByTestId('knowledge-panel').getByRole('button', { name: 'Close knowledge panel' });
    const box = await close.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(44);
    expect(box?.height).toBeGreaterThanOrEqual(44);
    await close.tap();
    await expect(page.getByTestId('knowledge-panel')).toBeHidden();
  });

  // Android Chrome otherwise lays the keyboard over the page, composer and all;
  // resizes-content shrinks the page above it instead. iOS ignores the key.
  test('the keyboard resizes the page rather than covering the composer', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await expect(page.locator('meta[name="viewport"]')).toHaveAttribute('content', /interactive-widget=resizes-content/);
  });

  // Without viewport-fit=cover every env(safe-area-inset-*) is 0 and the home
  // bar and notch sit over the composer, the drawer and the panels.
  test('the page opts into the safe areas, and pads where they would cover it', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await expect(page.locator('meta[name="viewport"]')).toHaveAttribute('content', /viewport-fit=cover/);
    // No notch here, so the insets are 0 and the usual padding stays.
    const header = page.locator('header').first();
    expect(await header.evaluate((h) => getComputedStyle(h).paddingTop)).toBe('8px');
    const composer = page.getByTestId('composer-textarea').locator('xpath=ancestor::div[contains(@class,"safe-area-inset-bottom")][1]');
    expect(await composer.evaluate((el) => getComputedStyle(el).paddingBottom)).toBe('16px');
  });
});

// The install banner waits for some use (2026-12-22): it showed on the very
// first visit, and over Settings, which is drawn while the chat is empty.
test.describe('the install banner on a phone', () => {
  const banner = (page: Page) => page.getByText(/^Install Munin/);
  // In a host application there is none (embedded.spec.ts).
  test.skip(({ appBase }) => appBase !== '/', 'not in a host application');

  test('stays away on the first visit, even after a reply, and shows on a later visit', async ({ page, context }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'New chat' }).first().tap();
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    // The banner's timer is 3 s; it must not show after it either.
    await page.waitForTimeout(3500);
    await expect(banner(page)).toBeHidden();

    // A new tab is a new visit: sessionStorage starts empty, localStorage stays.
    const later = await context.newPage();
    await installMocks(later);
    await later.goto('/');
    await expect(banner(later)).toBeVisible({ timeout: 6000 });
  });

  test('never covers Settings, and Dismiss keeps it away', async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem('munin_pwa_first_reply_visit', 'an-earlier-visit'));
    await installMocks(page);
    await page.goto('/');
    await expect(banner(page)).toBeVisible({ timeout: 6000 });

    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Settings' }).tap();
    await expect(page.getByTestId('phone-title')).toHaveText('Settings');
    await expect(banner(page)).toBeHidden();

    await page.goBack();
    await expect(banner(page)).toBeVisible();
    await page.getByRole('button', { name: 'Dismiss' }).tap();
    await expect(banner(page)).toBeHidden();
    await page.reload();
    await page.waitForTimeout(3500);
    await expect(banner(page)).toBeHidden();
  });
});

// On a phone the Compute and Knowledge heads stayed pinned, about 365 of 844 px
// above a job log (2026-12-22). They now scroll away with the content.
test.describe('the page heads on a phone scroll away with the content', () => {
  const headGone = (page: Page) =>
    page.locator('.page-head').evaluate((el) => el.getBoundingClientRect().bottom <= 0);

  test('Compute', async ({ page }) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    for (let i = 0; i < 12; i++) broker.seed({ name: `run ${i}`, state: 'done', exit_code: 0 });
    await page.goto('/compute');
    await expect(page.getByText('run 0', { exact: true })).toBeVisible();
    const scroller = page.getByTestId('page-scroller');
    await scroller.evaluate((el) => el.scrollTo(0, 600));
    await expect.poll(() => headGone(page)).toBe(true);
    // The app header stays.
    await expect(page.getByRole('button', { name: 'Show sidebar' })).toBeInViewport();
  });

  test('Knowledge', async ({ page }) => {
    const topics = Array.from({ length: 30 }, (_, i) => ({ slug: `topic-${i}`, label: `Topic ${i}`, paper_count: 30 - i }));
    await installMocks(page);
    await installJobsMocks(page);
    await page.route('**/api/tags', (r) => r.fulfill({ json: { topics, groups: [], contributors: [], contributor_count: 0 } }));
    await page.goto('/knowledge');
    await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
    const scroller = page.getByTestId('page-scroller');
    await expect.poll(() => scroller.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(400);
    await scroller.evaluate((el) => el.scrollTo(0, 600));
    await expect.poll(() => headGone(page)).toBe(true);
  });
});

// Back (Android's gesture, iOS's edge swipe) closes what covers the chat and
// stays in it. With Sources open it went to "/" and left the panel over a new
// empty chat (2026-12-22).
test.describe('Back on a phone closes the top overlay and stays in the chat', () => {
  const tags = (page: Page) =>
    page.route('**/api/tags', (r) => r.fulfill({ json: { topics: [{ tag: 'biology', count: 3 }], groups: [], contributors: [], contributor_count: 0 } }));

  async function backCloses(page: Page, overlay: ReturnType<Page['getByRole']>) {
    await expect(overlay).toBeVisible();
    const url = page.url();
    await page.goBack();
    await expect(overlay).toBeHidden();
    expect(page.url()).toBe(url);
  }

  test('the Sources panel, and the chat options menu that opens it', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await tags(page);
    await page.goto('/');
    await send(page);
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);

    await page.getByRole('button', { name: 'Chat options' }).tap();
    await backCloses(page, page.getByRole('menu', { name: 'Chat options' }));

    await page.getByRole('button', { name: 'Chat options' }).tap();
    await page.getByRole('menuitemcheckbox', { name: /Sources/ }).tap();
    await backCloses(page, page.getByTestId('knowledge-panel'));
    await expect(page.getByTestId('composer-textarea')).toBeVisible();

    // The closed menu left no entry behind: the next Back leaves the chat.
    await page.goBack();
    await expect(page).toHaveURL(/\/$/);
  });

  test('the Sources panel closed by its button leaves no entry behind', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await tags(page);
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Chat options' }).tap();
    await page.getByRole('menuitemcheckbox', { name: /Sources/ }).tap();
    await page.getByTestId('knowledge-panel').getByRole('button', { name: 'Close knowledge panel' }).tap();
    await expect(page.getByTestId('knowledge-panel')).toBeHidden();
    // The panel steps off its entry a tick after it closes.
    await expect.poll(() => page.evaluate(() => (history.state?.muninLayers ?? []).length)).toBe(0);
    await page.goBack();
    await expect(page).toHaveURL(/\/$/);
  });

  test('the Report dialog', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Chat options' }).tap();
    await page.getByRole('menuitem', { name: 'Report this chat' }).tap();
    await backCloses(page, page.getByRole('heading', { name: 'Report this chat' }));
  });

  test('the Mode and Attach menus', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByTestId('mode-chip').tap();
    await backCloses(page, page.getByRole('menu', { name: 'Mode' }));
    await page.getByTestId('composer-attach').tap();
    await backCloses(page, page.getByRole('menu', { name: 'Attach' }));
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
  });

  test('Search, and the drawer under it', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    const drawer = page.getByRole('dialog', { name: 'Menu' });
    await page.getByRole('button', { name: 'Search chats' }).tap();
    await backCloses(page, page.getByRole('dialog', { name: 'Search your chats' }));
    await backCloses(page, drawer);
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
  });

  test('the Munin Code dialog', async ({ page, appBase }) => {
    test.skip(appBase !== '/', 'no Munin Code in a host application');
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Munin Code' }).tap();
    await backCloses(page, page.getByRole('dialog', { name: 'Munin Code' }));
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    await expect(page.getByRole('dialog', { name: 'Menu' })).toBeHidden();
  });

  // The drawer closed as the dialog opened; its entry under the dialog's must
  // not open it again when the dialog closes by its own button.
  test('the Munin Code dialog closed by its button leaves the drawer closed', async ({ page, appBase }) => {
    test.skip(appBase !== '/', 'no Munin Code in a host application');
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    const url = page.url();
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Munin Code' }).tap();
    const dialog = page.getByRole('dialog', { name: 'Munin Code' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Close', exact: true }).tap();
    await expect(dialog).toBeHidden();
    await expect.poll(() => page.evaluate(() => history.state?.muninOverlay?.depth ?? 0)).toBe(0);
    await expect(page.getByRole('dialog', { name: 'Menu' })).toBeHidden();
    expect(page.url()).toBe(url);
  });
});

// Compute and Knowledge had no menu on a phone: only their own name, Chat and
// Upload, so Settings, Docs or the other page meant a trip through the chat.
// They now open the chat's drawer from the same menu button (2026-12-22).
const headerOverflow = (page: Page) =>
  page.locator('header').first().evaluate((h) => {
    const right = h.getBoundingClientRect().right;
    return Math.max(0, ...Array.from(h.querySelectorAll('a, button, span')).map((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 0 ? Math.ceil(r.right - right) : 0;
    }));
  });

for (const [path, heading, other, otherUrl] of [
  ['compute', 'Compute', 'Knowledge', /\/knowledge$/],
  ['knowledge', 'Knowledge Base', 'Compute', /\/compute$/],
] as const) {
  test.describe(`the ${path} page on a phone`, () => {
    for (const width of [390, 360]) {
      test(`has the chat's menu button at ${width}px, and its drawer reaches the other page`, async ({ page }) => {
        await page.setViewportSize({ width, height: 800 });
        await installMocks(page);
        await installJobsMocks(page);
        await page.goto(`/${path}`);
        await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
        const menu = page.getByRole('button', { name: 'Show sidebar' });
        const box = await menu.boundingBox();
        expect(box?.width).toBeGreaterThanOrEqual(44);
        expect(box?.height).toBeGreaterThanOrEqual(44);
        expect(await headerOverflow(page)).toBe(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(0);

        await menu.tap();
        const drawer = page.getByRole('dialog', { name: 'Menu' });
        await expect(drawer).toBeVisible();
        await drawer.getByRole('link', { name: other, exact: true }).tap();
        await expect(page).toHaveURL(otherUrl);
        await expect(drawer).toBeHidden();
      });
    }

    test('the drawer closes with Back, and its chats and New chat leave the page', async ({ page }) => {
      await installMocks(page, { conversations: [conversationSummary('cA', 'Conversation A')] });
      await installJobsMocks(page);
      await page.goto(`/${path}`);
      const menu = page.getByRole('button', { name: 'Show sidebar' });
      const drawer = page.getByRole('dialog', { name: 'Menu' });

      await menu.tap();
      await expect(drawer).toBeVisible();
      await page.goBack();
      await expect(drawer).toBeHidden();
      await expect(page).toHaveURL(new RegExp(`/${path}$`));

      await menu.tap();
      await drawer.getByRole('link', { name: 'Conversation A' }).tap();
      await expect(page).toHaveURL(/\/c\/cA$/);
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeHidden();
      await expect(page.getByTestId('composer-textarea')).toBeVisible();

      await page.goto(`/${path}`);
      await menu.tap();
      await drawer.getByRole('link', { name: 'New chat' }).tap();
      await expect(page).toHaveURL(/\/$/);
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeHidden();
      await expect(page.getByTestId('composer-textarea')).toBeVisible();
    });
  });
}

// The phone review (2026-12-22) measured these controls at 19 to 36 px. Each is
// now at least 44 x 44 px below md (Apple's minimum); the icons keep their size.
test.describe('touch targets on a phone are at least 44 x 44 px', () => {
  const codeReply = () => [
    ev.conversation('conv-e2e'), ev.routing('code'),
    ...tokens('Run this:\n\n```python\nprint(1)\n```\n\nDone.'),
    ev.done(),
  ];

  async function expectTargets(targets: [string, ReturnType<Page['getByRole']>][]) {
    for (const [name, target] of targets) {
      await expect(target, name).toBeVisible();
      const box = await target.evaluate((el) => {
        const r = el.getBoundingClientRect();
        return { width: r.width, height: r.height };
      });
      expect(box.width, `${name} width`).toBeGreaterThanOrEqual(44);
      expect(box.height, `${name} height`).toBeGreaterThanOrEqual(44);
    }
  }

  test('the reply row, the code block and the composer', async ({ page }) => {
    await installMocks(page, { chatScript: codeReply() });
    await page.goto('/');
    await page.getByTestId('composer-textarea').fill('Show me');
    await page.getByTestId('composer-send').tap();
    await expect(page.getByRole('button', { name: 'Copy reply' })).toBeVisible();
    await expectTargets([
      ['Copy reply', page.getByRole('button', { name: 'Copy reply' })],
      ['Report this reply', page.getByRole('button', { name: 'Report this reply' })],
      ['code block Copy', page.getByRole('button', { name: 'Copy', exact: true })],
      ['Attach', page.getByTestId('composer-attach')],
      ['Mode', page.getByTestId('mode-chip')],
      ['Send', page.getByTestId('composer-send')],
    ]);
  });

  test('the drawer: a chat row menu and Close menu', async ({ page }) => {
    await installMocks(page, { conversations: [conversationSummary('cA', 'Conversation A')] });
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    const drawer = page.getByRole('dialog', { name: 'Menu' });
    await expectTargets([
      ['chat row More actions', drawer.getByRole('button', { name: 'More actions for Conversation A' })],
      ['Close menu', drawer.getByRole('button', { name: 'Close menu' })],
    ]);
  });

  test('the Settings tabs', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Settings' }).tap();
    const tabs = page.getByRole('tab');
    await expect(tabs.first()).toBeVisible();
    const all = await tabs.all();
    expect(all.length).toBeGreaterThan(1);
    await expectTargets(await Promise.all(all.map(async (t) => [`tab ${await t.textContent()}`, t] as [string, typeof t])));
  });

  test('the Compute header, filters and New job', async ({ page }) => {
    await installMocks(page);
    await installJobsMocks(page);
    await page.goto('/compute');
    const header = page.locator('header').first();
    const filters = page.getByRole('group', { name: 'Show jobs' }).getByRole('button');
    await expect(filters.first()).toBeVisible();
    await expectTargets([
      ['header Chat', header.getByRole('link', { name: 'Chat', exact: true })],
      ['theme toggle', page.getByTestId('theme-toggle')],
      ['New job', page.getByRole('button', { name: 'New job' })],
      ...await Promise.all((await filters.all()).map(async (f) => [`filter ${await f.textContent()}`, f] as [string, typeof f])),
    ]);
  });
});

test.describe('on a desktop the same changes stay out of the way', () => {
  test.use({ viewport: { width: 1440, height: 900 }, isMobile: false, hasTouch: false });

  test('the sidebar has no Knowledge row and fields keep their size', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await expect(page.getByRole('button', { name: 'Search chats' })).toBeVisible();
    await expect(page.locator('aside').getByRole('link', { name: 'Knowledge', exact: true })).toBeHidden();
    await page.getByRole('button', { name: 'Search chats' }).click();
    expect(await fontPx(page, 'Search conversations')).toBe(14);
  });

  test('Sources stays a side column, with no sheet, handle or backdrop', async ({ page }) => {
    await page.route('**/api/tags', (r) => r.fulfill({ json: { topics: [{ tag: 'biology', count: 3 }], groups: [], contributors: [], contributor_count: 0 } }));
    await installMocks(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Sources', exact: true }).click();
    const panel = page.getByTestId('knowledge-panel');
    await expect(panel).toBeVisible();
    await expect(panel).not.toHaveAttribute('data-sheet');
    await expect(page.getByTestId('knowledge-backdrop')).toHaveCount(0);
    const box = (await panel.boundingBox())!;
    expect(box.width).toBe(288);
    expect(box.y).toBeLessThan(100);
  });

  test('the artifact panel keeps its X and its toolbar at the top', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await page.getByTestId('composer-textarea').fill('Run it');
    await page.getByTestId('composer-send').click();
    const panel = page.getByTestId('artifact-panel');
    await expect(panel.getByRole('heading', { name: 'analysis.py' })).toBeVisible();
    await expect(panel.getByRole('button', { name: 'Close artifacts' })).toBeVisible();
    await expect(panel.getByRole('button', { name: 'Chat', exact: true })).toHaveCount(0);
    await expect(page.getByTestId('artifact-actions')).toHaveCount(0);
    const download = (await panel.getByRole('button', { name: 'Download' }).boundingBox())!;
    expect(download.y).toBeLessThan(200);
    expect(download.height).toBeLessThan(40);
  });

  test('the reply row and the composer keep their desktop sizes', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await page.getByTestId('composer-textarea').fill('Run it');
    await page.getByTestId('composer-send').click();
    const copy = page.getByRole('button', { name: 'Copy reply' });
    await expect(copy).toBeVisible();
    const size = (l: ReturnType<Page['getByTestId']>) => l.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return [r.width, r.height];
    });
    expect(await size(copy)).toEqual([32, 32]);
    expect(await size(page.getByTestId('composer-attach'))).toEqual([34, 34]);
    expect(await size(page.getByTestId('composer-send'))).toEqual([36, 36]);
    expect((await size(page.getByTestId('mode-chip')))[1]).toBe(32);
  });

  // From md up these pages keep their header as it was, with no menu button.
  for (const [width, path] of [[768, 'compute'], [1280, 'compute'], [768, 'knowledge'], [1280, 'knowledge']] as const) {
    test(`the ${path} page at ${width}px has no menu button and keeps its Chat link`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await installMocks(page);
      await installJobsMocks(page);
      await page.goto(`/${path}`);
      const header = page.locator('header').first();
      await expect(header.getByRole('link', { name: 'Chat', exact: true })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Show sidebar' })).toBeHidden();
      await expect(page.locator('aside')).toHaveCount(0);
    });

    test(`the ${path} page at ${width}px keeps its head pinned while the content scrolls`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await installMocks(page);
      await installJobsMocks(page);
      await page.goto(`/${path}`);
      await expect(page.locator('.page-head')).toBeVisible();
      expect(await page.getByTestId('page-scroller').evaluate((el) => getComputedStyle(el).overflowY)).toBe('hidden');
    });
  }
});

// D1 and D6 (2026-12-22): Sources is a bottom sheet on a phone, dragged up to
// full height or down to close, and the drawer swipes left to close.
test.describe('drag gestures on a phone', () => {
  const tags = (page: Page) =>
    page.route('**/api/tags', (r) => r.fulfill({ json: { topics: [{ tag: 'biology', count: 3 }], groups: [], contributors: [], contributor_count: 0 } }));

  // A finger drag. Chromium gets real touch events (touch-action decides what
  // the page sees); other engines get the mouse, which drives the same pointer events.
  async function drag(page: Page, browserName: string, from: { x: number; y: number }, to: { x: number; y: number }, steps = 8) {
    const at = (i: number) => ({ x: from.x + ((to.x - from.x) * i) / steps, y: from.y + ((to.y - from.y) * i) / steps });
    if (browserName === 'chromium') {
      const cdp = await page.context().newCDPSession(page);
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [from] });
      for (let i = 1; i <= steps; i++) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [at(i)] });
        await page.waitForTimeout(16);
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await cdp.detach();
      return;
    }
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    for (let i = 1; i <= steps; i++) {
      await page.mouse.move(at(i).x, at(i).y);
      await page.waitForTimeout(16);
    }
    await page.mouse.up();
  }

  /** Waits until the sheet's top stops moving. */
  async function settled(panel: Locator) {
    let last = -1;
    await expect.poll(async () => {
      const y = (await panel.boundingBox())?.y ?? -1;
      const still = y === last;
      last = y;
      return still;
    }).toBe(true);
  }

  async function openSources(page: Page) {
    await page.getByRole('button', { name: 'Chat options' }).tap();
    await page.getByRole('menuitemcheckbox', { name: /Sources/ }).tap();
    const panel = page.getByTestId('knowledge-panel');
    await expect(panel).toBeVisible();
    await settled(panel);
    return panel;
  }

  const handle = async (page: Page) => {
    const box = (await page.getByTestId('knowledge-drag').boundingBox())!;
    return { x: box.x + box.width / 3, y: box.y + 8 };
  };

  test('Sources opens as a sheet at about 60% height over a dimmed chat', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await tags(page);
    await page.goto('/');
    await send(page);
    const panel = await openSources(page);
    await expect(panel).toHaveAttribute('data-sheet', 'half');
    const box = (await panel.boundingBox())!;
    expect(box.height).toBeGreaterThan(844 * 0.55);
    expect(box.height).toBeLessThan(844 * 0.65);
    expect(box.y + box.height).toBeCloseTo(844, 0);
    await expect(page.getByTestId('knowledge-backdrop')).toBeVisible();
    // The close button keeps its 44px target in the sheet's header.
    const close = (await panel.getByRole('button', { name: 'Close knowledge panel' }).boundingBox())!;
    expect(close.height).toBeGreaterThanOrEqual(44);

    // A tap on the dimmed chat closes it, and Back then leaves the chat as before.
    await page.getByTestId('knowledge-backdrop').tap({ position: { x: 195, y: 100 } });
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);
    await expect.poll(() => page.evaluate(() => (history.state?.muninLayers ?? []).length)).toBe(0);
  });

  test('the sheet drags up to full height, and down to close', async ({ page, browserName }) => {
    await installMocks(page, { chatScript: script() });
    await tags(page);
    await page.goto('/');
    await send(page);
    const panel = await openSources(page);

    const start = await handle(page);
    await drag(page, browserName, start, { x: start.x, y: start.y - 250 });
    await expect(panel).toHaveAttribute('data-sheet', 'full');
    await expect.poll(async () => (await panel.boundingBox())!.height).toBeGreaterThan(844 * 0.9);
    await settled(panel);

    // A short drag down from full height settles at half, not closed.
    const top = await handle(page);
    await drag(page, browserName, top, { x: top.x, y: top.y + 100 }, 12);
    await expect(panel).toHaveAttribute('data-sheet', 'half');
    await expect(panel).toBeVisible();

    // A long drag down closes it and stays in the chat. `data-sheet` changes
    // before the sheet has moved, so wait before looking for the handle.
    await settled(panel);
    const half = await handle(page);
    await drag(page, browserName, half, { x: half.x, y: Math.min(half.y + 300, 830) });
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    await expect.poll(() => page.evaluate(() => (history.state?.muninLayers ?? []).length)).toBe(0);
  });

  test('a small drag on the sheet snaps back, and Back still closes it', async ({ page, browserName }) => {
    await installMocks(page, { chatScript: script() });
    await tags(page);
    await page.goto('/');
    await send(page);
    const panel = await openSources(page);
    const start = await handle(page);
    await drag(page, browserName, start, { x: start.x, y: start.y + 30 }, 15);
    await expect(panel).toHaveAttribute('data-sheet', 'half');
    await expect(panel).toBeVisible();
    const url = page.url();
    await page.goBack();
    await expect(panel).toBeHidden();
    expect(page.url()).toBe(url);
  });

  test('the drawer swipes left to close, and a vertical swipe leaves it open', async ({ page, browserName }) => {
    await installMocks(page, { conversations: [conversationSummary('cA', 'Conversation A')] });
    await page.goto('/');
    const drawer = page.getByRole('dialog', { name: 'Menu' });
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await expect(drawer).toBeVisible();

    const box = (await drawer.boundingBox())!;
    const mid = { x: box.x + box.width * 0.7, y: box.y + box.height / 2 };
    await drag(page, browserName, mid, { x: mid.x, y: mid.y - 120 });
    await expect(drawer).toBeVisible();

    await drag(page, browserName, mid, { x: 10, y: mid.y + 10 });
    await expect(drawer).toBeHidden();
    // Closed by the swipe, its history entry is gone too: Back leaves nothing open.
    await expect(page).toHaveURL(/\/$/);
  });

  // Search draws full screen inside the drawer: a sideways swipe on it is not
  // a swipe on the drawer, and closes neither.
  test('a sideways swipe on Search leaves Search and the drawer open', async ({ page, browserName }) => {
    await installMocks(page, { conversations: [conversationSummary('cA', 'Conversation A')] });
    await page.goto('/');
    const drawer = page.getByRole('dialog', { name: 'Menu' });
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByRole('button', { name: 'Search chats' }).tap();
    const search = page.getByRole('dialog', { name: 'Search your chats' });
    await expect(search).toBeVisible();
    const box = (await search.boundingBox())!;
    const mid = { x: box.x + box.width * 0.8, y: box.y + box.height / 2 };
    await drag(page, browserName, mid, { x: 10, y: mid.y + 5 });
    await expect(search).toBeVisible();
    await expect(drawer).toBeVisible();
  });

  test('a tap in the drawer still opens a chat', async ({ page }) => {
    await installMocks(page, { conversations: [conversationSummary('cA', 'Conversation A')] });
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByRole('dialog', { name: 'Menu' }).getByRole('link', { name: 'Conversation A' }).tap();
    await expect(page).toHaveURL(/\/c\/cA$/);
  });

  // D2 (2026-12-22): the artifact panel stays full screen on a phone, with a
  // labelled Chat button, a bottom action bar and drag-down to close.
  async function openArtifact(page: Page) {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByTestId('preview-ready').getByRole('button', { name: 'Open' }).tap();
    const panel = page.getByTestId('artifact-panel');
    await expect(panel.getByRole('heading', { name: 'analysis.py' })).toBeVisible();
    return panel;
  }

  test('the artifact panel has a Chat button at top left that goes back to the chat', async ({ page }) => {
    const panel = await openArtifact(page);
    const chat = panel.getByRole('button', { name: 'Chat', exact: true });
    await expect(chat).toHaveText('Chat');
    await expect(panel.getByRole('button', { name: 'Close artifacts' })).toHaveCount(0);
    const box = (await chat.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.x).toBeLessThan(40);
    expect(box.y).toBeLessThan(80);
    await chat.tap();
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);
    await expect.poll(() => page.evaluate(() => (history.state?.muninLayers ?? []).length)).toBe(0);
  });

  test('the artifact actions sit in a bottom bar of 44px buttons', async ({ page }) => {
    const panel = await openArtifact(page);
    const bar = page.getByTestId('artifact-actions');
    await expect(bar).toBeVisible();
    const barBox = (await bar.boundingBox())!;
    expect(barBox.y + barBox.height).toBeCloseTo(844, 0);
    for (const name of ['Edit', 'Copy', 'Download']) {
      const button = bar.getByRole('button', { name, exact: true });
      await expect(button).toBeVisible();
      const box = (await button.boundingBox())!;
      expect(box.height, name).toBeGreaterThanOrEqual(44);
      expect(box.width, name).toBeGreaterThanOrEqual(44);
    }
    // The header keeps only the way out, the list and the title.
    await expect(page.getByTestId('artifact-drag').getByRole('button', { name: 'Download' })).toHaveCount(0);
    await bar.getByRole('button', { name: 'Edit', exact: true }).tap();
    await expect(panel.getByRole('textbox', { name: 'Artifact content' })).toBeVisible();
    await expect(bar).toBeHidden();
  });

  test('the artifact panel drags down from its header to close, and a small drag snaps back', async ({ page, browserName }) => {
    const panel = await openArtifact(page);
    const box = (await page.getByTestId('artifact-drag').boundingBox())!;
    const start = { x: box.x + box.width / 2, y: box.y + 6 };
    await drag(page, browserName, start, { x: start.x, y: start.y + 40 }, 10);
    await expect(panel).toBeVisible();
    await expect.poll(async () => (await panel.boundingBox())!.y).toBe(0);

    await drag(page, browserName, start, { x: start.x, y: start.y + 300 });
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/c\/conv-e2e$/);
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
    await expect.poll(() => page.evaluate(() => (history.state?.muninLayers ?? []).length)).toBe(0);
  });
});

// The composer on an empty chat sits where it sits in a running chat: at the
// bottom, in the thumb's reach, with the greeting above it.
test.describe('the empty chat on a phone', () => {
  test('docks the composer at the bottom, greeting above it', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    const bubble = (await page.locator('#composer-bubble').boundingBox())!;
    expect(844 - (bubble.y + bubble.height)).toBeLessThan(120);
    const greeting = (await page.getByTestId('empty-greeting').boundingBox())!;
    expect(greeting.y + greeting.height).toBeLessThanOrEqual(bubble.y);
    await expect(page.getByTestId('composer-disclaimer')).toBeVisible();
  });
});

const longReply = () => [
  ev.conversation('conv-land'), ev.routing('general'),
  ...tokens(Array.from({ length: 40 }, (_, i) => `Paragraph ${i + 1} of a long answer.\n\n`).join(''), 8),
  ev.done(),
];

// A phone on its side (844 x 390): the review measured 125 px of transcript.
test.describe('a phone in landscape', () => {
  test.use({ viewport: { width: 844, height: 390 } });

  test('drops the disclaimer, folds the composer to one row and leaves the transcript the room', async ({ page }) => {
    await installMocks(page, { chatScript: longReply() });
    await page.goto('/');
    await expect(page.getByTestId('composer-disclaimer')).toBeHidden();
    await page.getByTestId('composer-textarea').fill('Tell me a lot');
    await page.getByTestId('composer-send').tap();
    await expect(page.getByText('Paragraph 40 of a long answer.')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('composer-send')).toBeVisible();
    await expect(page.getByTestId('composer-disclaimer')).toBeHidden();

    // One row: Attach, the box and Send share a line.
    const box = (await page.getByTestId('composer-textarea').boundingBox())!;
    const send = (await page.getByTestId('composer-send').boundingBox())!;
    const attach = (await page.getByRole('button', { name: 'Attach' }).first().boundingBox())!;
    for (const b of [send, attach]) {
      expect(Math.abs((b.y + b.height / 2) - (box.y + box.height / 2))).toBeLessThan(12);
    }
    expect(attach.x).toBeLessThan(box.x);
    expect(send.x).toBeGreaterThan(box.x + box.width - 1);
    expect(send.height).toBeGreaterThanOrEqual(44);

    const scroller = page.getByTestId('sent-message-spacer').locator('..');
    const area = (await scroller.boundingBox())!;
    expect(area.height).toBeGreaterThan(180);

    // Scrolled up, the jump button sits inside the list's bottom padding, so
    // with the list at its end the last line stays clear of it.
    await scroller.evaluate((el) => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')); });
    const jump = page.getByRole('button', { name: 'Scroll to bottom' });
    await expect(jump).toBeVisible();
    const j = (await jump.boundingBox())!;
    expect(j.height).toBeGreaterThanOrEqual(44);
    const padBottom = await scroller.evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom));
    expect(padBottom).toBeGreaterThanOrEqual(area.y + area.height - j.y);
  });
});

// A short desktop window is landscape and under 500px tall too, but has a mouse.
test.describe('a short desktop window keeps the desktop composer', () => {
  test.use({ viewport: { width: 1280, height: 480 }, isMobile: false, hasTouch: false });

  test('the disclaimer stays and the controls keep their second row', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await expect(page.getByTestId('composer-disclaimer')).toBeVisible();
    const box = (await page.getByTestId('composer-textarea').boundingBox())!;
    const send = (await page.getByTestId('composer-send').boundingBox())!;
    expect(send.y).toBeGreaterThanOrEqual(box.y + box.height - 1);
  });
});

// An upright phone with the keyboard open: the page shrinks to about 360 x 300,
// wider than tall, but it is not on its side.
test.describe('an upright phone with the keyboard open', () => {
  test.use({ viewport: { width: 360, height: 300 } });

  test('keeps the disclaimer', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await expect(page.getByTestId('composer-disclaimer')).toBeAttached();
    await expect(page.getByTestId('composer-disclaimer')).not.toHaveCSS('display', 'none');
  });
});

test.describe('on a desktop the empty chat and the composer keep their layout', () => {
  test.use({ viewport: { width: 1440, height: 900 }, isMobile: false, hasTouch: false });

  test('the composer stays centred with the disclaimer under it, its controls on a second row', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    const bubble = (await page.locator('#composer-bubble').boundingBox())!;
    expect(900 - (bubble.y + bubble.height)).toBeGreaterThan(250);
    await expect(page.getByTestId('composer-disclaimer')).toBeVisible();
    const box = (await page.getByTestId('composer-textarea').boundingBox())!;
    const send = (await page.getByTestId('composer-send').boundingBox())!;
    expect(send.y).toBeGreaterThanOrEqual(box.y + box.height - 1);
  });
});
