import { test, expect, type Page } from '@playwright/test';
import { installMocks } from './fixtures/mock';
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
});
