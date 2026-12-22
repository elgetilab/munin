import { test, expect, type Page } from '@playwright/test';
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
  test('form fields are at least 16px, so iOS does not zoom in on them', async ({ page }) => {
    await installMocks(page);
    await page.goto('/');
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByRole('button', { name: 'Search chats' }).tap();
    expect(await fontPx(page, 'Search conversations')).toBeGreaterThanOrEqual(16);
    await page.keyboard.press('Escape');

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
    for (const name of ['Back to artifact list', 'Close artifacts']) {
      const box = await panel.getByRole('button', { name }).boundingBox();
      expect(box?.width, name).toBeGreaterThanOrEqual(44);
      expect(box?.height, name).toBeGreaterThanOrEqual(44);
    }
    await panel.getByRole('button', { name: 'Close artifacts' }).tap();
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

  test('the Munin Code dialog', async ({ page }) => {
    await installMocks(page, { chatScript: script() });
    await page.goto('/');
    await send(page);
    await page.getByRole('button', { name: 'Show sidebar' }).tap();
    await page.getByText('e2e@test.local').tap();
    await page.getByRole('menuitem', { name: 'Munin Code' }).tap();
    await backCloses(page, page.getByRole('dialog', { name: 'Munin Code' }));
    await expect(page.getByTestId('composer-textarea')).toBeVisible();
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
  }
});
