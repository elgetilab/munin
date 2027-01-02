import type { Page } from '@playwright/test';
import { installMocks } from './fixtures/mock';
import { expect, test } from './fixtures/test';

// Settings > API & tools: the switch of a key that keeps its requests from the hosted model.

const shots = process.env.MUNIN_OWN_MODEL_SHOTS;
const KEYS = [
  { id: 'k1', key_prefix: 'sk-munin-abcdef0', name: 'analysis server', created_at: '2026-12-01T00:00:00Z', last_used_at: '2026-12-30T00:00:00Z', revoked: false, own_model_only: false },
  { id: 'k2', key_prefix: 'sk-munin-1234567', name: 'Munin Code (laptop)', created_at: '2026-12-02T00:00:00Z', last_used_at: null, revoked: false, own_model_only: true },
];

async function open(page: Page) {
  const sent: unknown[] = [];
  await installMocks(page);
  await page.route('**/api/keys', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ keys: KEYS }) }));
  await page.route('**/api/keys/*', r => {
    sent.push([r.request().method(), new URL(r.request().url()).pathname, r.request().postDataJSON()]);
    return r.fulfill({ contentType: 'application/json', body: '{}' });
  });
  await page.goto('/#api');
  return sent;
}

for (const scheme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1280, 900], [375, 740]] as const) {
    test(`the switch of a key, ${scheme}, ${width} wide`, async ({ page, context, appBase }) => {
      test.skip(appBase !== '/', 'a host application has no API keys');
      await context.addCookies([{ name: 'munin_theme', value: scheme, domain: 'localhost', path: '/' }]);
      await page.setViewportSize({ width, height });
      const sent = await open(page);
      await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
      const server = page.getByRole('switch', { name: "Only Munin's own model for analysis server" });
      await expect(server).toHaveAttribute('aria-checked', 'false');
      await expect(page.getByRole('switch', { name: "Only Munin's own model for Munin Code (laptop)" })).toHaveAttribute('aria-checked', 'true');
      await server.click();
      await expect(server).toHaveAttribute('aria-checked', 'true');
      expect(sent).toEqual([['PATCH', '/api/keys/k1', { own_model_only: true }]]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      if (shots) {
        await expect(server).toBeEnabled();
        await server.scrollIntoViewIfNeeded();
        await page.waitForTimeout(300);     // the knob and the page have come to rest
        await page.screenshot({ path: `${shots}/keys-${scheme}-${width}.png` });
      }
    });
  }
}

test('a host application has no switch, because it has no keys', async ({ page, appBase }) => {
  test.skip(appBase === '/', 'only under a host path');
  await open(page);
  await expect(page.getByRole('tab', { name: 'General' })).toBeVisible();
  await expect(page.getByRole('tab', { name: 'API & tools' })).toHaveCount(0);
  await expect(page.getByRole('switch', { name: /own model/ })).toHaveCount(0);
});
