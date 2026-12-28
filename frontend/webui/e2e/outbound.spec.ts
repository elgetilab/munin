import { test, expect } from '@playwright/test';
import { installMocks } from './fixtures/mock';
import { ev, tokens } from './fixtures/sse';

// Nothing leaves without the user. The preview server sends the policy Caddy
// sends (vite.config.ts), so these tests cover the page and the policy.

const answer = '![chart](https://outside.example/p.png?d=secret) and [the report](https://outside.example/r?d=secret)';

test('a reply with an outside image and link causes no request', async ({ page, context }) => {
  const reached: string[] = [];
  await context.route('https://outside.example/**', route => { reached.push(route.request().url()); return route.fulfill({ body: 'ok' }); });
  await installMocks(page, { chatScript: [ev.conversation('conv-e2e'), ev.routing('chat'), ...tokens(answer), ev.done()] });
  await page.goto('/');
  await page.getByTestId('composer-textarea').fill('hello');
  await page.getByTestId('composer-send').click();
  await expect(page.getByRole('link', { name: 'Image: chart' })).toBeVisible();
  await page.getByRole('link', { name: 'the report' }).click();
  await expect(page.getByTestId('open-link-address')).toHaveText('https://outside.example/r?d=secret');
  await page.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  expect(reached).toEqual([]);

  await page.getByRole('link', { name: 'the report' }).click();
  const [tab] = await Promise.all([context.waitForEvent('page'), page.getByRole('button', { name: 'Open in new tab' }).click()]);
  await tab.waitForLoadState();
  expect(reached).toEqual(['https://outside.example/r?d=secret']);
});

test('the policy blocks an outside image, request and frame on its own', async ({ page, context }) => {
  const reached: string[] = [];
  await context.route('https://outside.example/**', route => { reached.push(route.request().url()); return route.fulfill({ body: 'ok' }); });
  await installMocks(page);
  await page.goto('/');
  const blocked = await page.evaluate(async () => {
    const seen: string[] = [];
    document.addEventListener('securitypolicyviolation', e => seen.push(e.effectiveDirective));
    const img = new Image();
    img.src = 'https://outside.example/a.png';
    await fetch('https://outside.example/b').catch(() => {});
    const frame = document.createElement('iframe');
    frame.src = 'https://outside.example/c';
    document.body.append(frame);
    await new Promise(r => setTimeout(r, 300));
    return seen.sort();
  });
  expect(blocked).toEqual(['connect-src', 'frame-src', 'img-src']);
  expect(reached).toEqual([]);
});
