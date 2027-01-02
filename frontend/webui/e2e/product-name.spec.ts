import { execFileSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Page } from '@playwright/test';
import { installMocks } from './fixtures/mock';
import { PERSONAS } from './fixtures/scenarios';
import { ev, tokens } from './fixtures/sse';
import { expect, test } from './fixtures/test';

// The built page with another name, as publish.sh writes it (docs/PRODUCT-NAME.md).
// The unit test src/productName.test.ts looks at every text; this one at what is drawn.

const LOGO = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle cx="4" cy="4" r="4" fill="#c00"/></svg>';
let index = '', manifest = '';

test.beforeAll(() => {
  const dir = mkdtempSync(join(tmpdir(), 'munin-name-'));
  for (const d of ['dist', 'out', 'brand']) mkdirSync(join(dir, d));
  for (const f of ['index.html', 'manifest.json']) copyFileSync(join('../static/chat', f), join(dir, 'dist', f));
  writeFileSync(join(dir, 'brand/ada.svg'), LOGO);
  execFileSync('sh', ['publish.sh'], { env: {
    PATH: process.env.PATH, DIST: join(dir, 'dist'), OUT: join(dir, 'out'), BRAND: join(dir, 'brand'),
    MUNIN_PRODUCT_NAME: 'Ada Lab', MUNIN_LOGO: 'ada.svg', MUNIN_ACCENT_DARK: '#ffaa00', MUNIN_ACCENT_LIGHT: '#7a3c00',
    MUNIN_CONTACT_URL: 'mailto:ada@example.org', MUNIN_IMPRINT_URL: 'https://example.org/imprint',
  } });
  index = readFileSync(join(dir, 'out/index.html'), 'utf-8');
  manifest = readFileSync(join(dir, 'out/manifest.json'), 'utf-8');
  rmSync(dir, { recursive: true });
});

async function open(page: Page, base: string) {
  const asked: string[] = [];
  await installMocks(page, { chatScript: [ev.conversation('conv-e2e'), ev.routing('chat'), ...tokens('Hello.'), ev.done()] });
  // The names of the modes come from retrieval, which has the setting too.
  await page.route('**/api/personas', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(PERSONAS).replaceAll('Munin', 'Ada Lab') }));
  await page.route(/\/shared\/brand-\w+\.css$/, r => r.fulfill({
    contentType: 'text/css', body: readFileSync(join('../static/shared', new URL(r.request().url()).pathname.split('/').pop()!), 'utf-8') }));
  await page.route('**/brand/**', r => { asked.push(new URL(r.request().url()).pathname); return r.fulfill({ contentType: 'image/svg+xml', body: LOGO }); });
  // Under a host's path the gateway puts the path in front (frontend/gateway/host_page.py).
  const html = base === '/' ? index : index
    .replace('name="munin-base" content="/"', `name="munin-base" content="${base}"`)
    .replace('name="munin-embedded" content="0"', 'name="munin-embedded" content="1"')
    .replace(/(src="|href="|url\(")\/(?!\/)/g, `$1${base}`);
  await page.route(u => u.pathname === base, r => r.fulfill({ contentType: 'text/html', body: html }));
  await page.goto('/');
  return asked;
}

/** What is on the page to read, without the lines that are about the software itself. */
const named = (page: Page) => page.evaluate(() => {
  const copy = document.body.cloneNode(true) as HTMLElement;
  copy.querySelectorAll('[data-testid="about-munin"], script, style').forEach(e => e.remove());
  const attributes = [...copy.querySelectorAll('*')].flatMap(e => ['alt', 'title', 'aria-label', 'placeholder'].map(a => e.getAttribute(a) ?? ''));
  return [document.title, copy.textContent ?? '', ...attributes].join('\n').replace(/Munin Code|Cite Munin/g, '').match(/.{0,40}Munin.{0,40}/g) ?? [];
});

test('the page has the name, the logo, the colour and the links, and says what it is based on', async ({ page, appBase }) => {
  const asked = await open(page, appBase);
  await expect(page.getByTestId('composer-textarea')).toHaveAttribute('placeholder', /Ask Ada Lab/);
  await expect(page).toHaveTitle(/Ada Lab/);
  const logo = page.getByRole('img', { name: 'Ada Lab' }).first();
  await expect(logo).toHaveAttribute('src', `${appBase}brand/ada.svg`);
  await expect(logo).toHaveCSS('filter', 'none');
  await expect.poll(() => asked).toContain(`${appBase}brand/ada.svg`);
  const light = await page.evaluate(() => document.documentElement.dataset.theme === 'light');
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--color-accent').trim()))
    .toBe(light ? '#7a3c00' : '#ffaa00');
  await page.getByTestId('composer-textarea').fill('hello');
  await page.getByTestId('composer-send').click();
  await expect(page.getByText('Hello.', { exact: true })).toBeVisible();
  expect(await named(page)).toEqual([]);

  await page.goto('/#credit');
  const about = page.getByTestId('about-munin');
  await expect(about).toContainText('Based on Munin, free software under the Apache License 2.0');
  await expect(about.getByRole('link', { name: 'Imprint' })).toHaveAttribute('href', 'https://example.org/imprint');
  await expect(about.getByRole('link', { name: 'Contact' })).toHaveAttribute('href', 'mailto:ada@example.org');
  await expect(about.getByRole('link', { name: 'Privacy' })).toHaveCount(0);
  for (const tab of ['General', 'Personalization', 'Documents', 'Credit']) {
    await page.getByRole('tab', { name: tab }).click();
    expect(await named(page)).toEqual([]);
  }
});

test('the installed app has the name and the logo', () => {
  const m = JSON.parse(manifest);
  expect([m.name, m.short_name, m.icons[0].src]).toEqual(['Ada Lab', 'Ada Lab', '/brand/ada.svg']);
});

test('without settings the page is Munin', async ({ page }) => {
  await installMocks(page);
  await page.goto('/');
  await expect(page.getByTestId('composer-textarea')).toHaveAttribute('placeholder', /Ask Munin/);
  await expect(page.locator('link[href*="brand-"]')).toHaveCount(0);
  await expect(page.locator('img[src*="/brand/"]')).toHaveCount(0);
});
