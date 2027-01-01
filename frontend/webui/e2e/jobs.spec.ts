import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { CLUSTER_DRAINED, installJobsMocks } from './fixtures/jobs';

// The Jobs page against a fake broker (e2e/fixtures/jobs.ts): a job from the
// form to its results, and the page's header at each width. The contrast of
// the Jobs page and the admin Jobs tab is checked in contrast.spec.ts.

const SCRIPT = 'import numpy as np\nprint(np.arange(3).sum())\n';

// Polling waits up to 10 s while a job is queued (JobDetail).
const POLL = { timeout: 15_000 };

const horizontalOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
// How far the page header's contents reach past its right edge.
const headerOverflow = (page: Page) =>
  page.locator('header').first().evaluate((h) => {
    const right = h.getBoundingClientRect().right;
    return Math.max(0, ...Array.from(h.querySelectorAll('a, button, span')).map((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 0 ? Math.ceil(r.right - right) : 0;
    }));
  });

test.describe('jobs', () => {
  test('submit a job from the page, watch it run, and open its results', async ({ page, appBase }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await installMocks(page);
    const broker = await installJobsMocks(page);
    await page.goto('/');

    await page.getByRole('link', { name: 'Compute', exact: true }).click();
    await expect(page).toHaveURL(/\/compute$/);
    await expect(page.getByText('No jobs yet. Start one with New job.')).toBeVisible();

    await page.getByRole('button', { name: 'New job' }).click();
    await expect(page).toHaveURL(/\/compute\/new$/);
    await expect(page.getByText(/It has no network/)).toBeVisible();
    await page.getByLabel('Name').fill('sum check');
    await page.getByLabel('Choose input files').setInputFiles([
      { name: 'sum.py', mimeType: 'text/x-python', buffer: Buffer.from(SCRIPT) },
      { name: 'data.csv', mimeType: 'text/csv', buffer: Buffer.from('a,b\n1,2\n') },
    ]);
    const inputs = page.getByRole('list', { name: 'Input files' });
    await expect(inputs.getByText('Uploaded')).toHaveCount(2);
    await expect(page.getByLabel('File to run')).toHaveValue('sum.py');
    await page.getByLabel('CPUs').fill('4');
    await page.getByRole('button', { name: 'Submit job' }).click();

    // The bytes arrived whole, and the draft got the form's fields.
    const job = broker.jobs[0];
    expect(broker.files[job.id]['in/sum.py'].toString()).toBe(SCRIPT);
    expect(job.resources.cpus).toBe(4);
    expect(job.entry).toBe('sum.py');

    await expect(page).toHaveURL(new RegExp(`/compute/${job.id}$`));
    await expect(page.getByRole('heading', { name: 'sum check' })).toBeVisible();
    await expect(page.getByText('Queued', { exact: true })).toBeVisible();
    await expect(page.getByText('Number 1 in the Compute queue.')).toBeVisible();

    broker.advance();
    await expect(page.getByText('Running', { exact: true })).toBeVisible(POLL);
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('[fake] t=2s', POLL);
    await expect(page.getByRole('button', { name: 'Cancel job' })).toBeVisible();

    broker.advance();
    await expect(page.getByText('Done', { exact: true })).toBeVisible(POLL);
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('done', POLL);
    await expect(page.getByText(/^Finished in/)).toBeVisible();
    const results = page.getByRole('list', { name: 'Results' });
    await expect(results.getByText('result.txt')).toBeVisible();
    await results.getByRole('button', { name: 'Show result.txt' }).click();
    await expect(page.getByText(`ok ${job.id}`)).toBeVisible();
    await results.getByRole('button', { name: 'Show table.csv' }).click();
    await expect(page.getByRole('cell', { name: '2' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download results (zip)' })).toHaveAttribute('href', `${appBase}api/jobs/${job.id}/zip?area=results`);

    // Run again with changes: an editable copy with the same inputs.
    await page.getByRole('button', { name: 'Run again with changes' }).click();
    await expect(page.getByRole('heading', { name: 'Run again with changes' })).toBeVisible();
    await expect(page.getByLabel('Name')).toHaveValue('sum check');
    await expect(page.getByRole('list', { name: 'Input files' }).getByText('sum.py')).toBeVisible();
    await expect(page.getByLabel('CPUs')).toHaveValue('4');

    // The list has both, and Back returns through the pages.
    await page.getByRole('link', { name: /All jobs/ }).click();
    await expect(page.getByRole('table')).toContainText('sum check');
    await expect(page.getByRole('row', { name: /Done/ })).toBeVisible();
    await page.goBack();
    await expect(page.getByRole('heading', { name: 'Run again with changes' })).toBeVisible();
  });

  test('a third job is refused with the reason', async ({ page }) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    broker.seed({ name: 'one', state: 'running', started_at: '2026-12-21T10:01:00Z' });
    broker.seed({ name: 'two', state: 'queued', queue_position: 1, wait_reason: 'capacity' });
    await page.goto('/compute/new');
    await expect(page.getByText(/You already have 2 jobs queued or running/).first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Submit job' })).toBeVisible();
  });

  for (const width of [390, 768, 1024, 1280]) {
    test(`the Compute page header fits at ${width}px`, async ({ page, appBase }) => {
      await page.setViewportSize({ width, height: 900 });
      await installMocks(page);
      await installJobsMocks(page);
      await page.goto('/compute');
      await expect(page.getByRole('heading', { name: 'Compute', exact: true })).toBeVisible();
      expect(await horizontalOverflow(page)).toBe(0);
      expect(await headerOverflow(page)).toBe(0);
      const header = page.locator('header').first();
      const box = await header.boundingBox();
      expect(box?.height ?? 0).toBeLessThan(60);
      // On a phone the menu button opens the chat's drawer, whose account menu has Upload.
      for (const name of width < 768 || appBase !== '/' ? ['Chat'] : ['Chat', 'Upload']) {
        const link = header.getByRole('link', { name, exact: true });
        await expect(link).toBeInViewport();
      }
      if (width < 768) await expect(header.getByRole('button', { name: 'Show sidebar' })).toBeInViewport();
      await expect(header.getByText('Compute', { exact: true })).toBeInViewport();
    });
  }

  for (const width of [390, 1280]) {
    test(`the cluster load sits above the list and fits at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await installMocks(page);
      await installJobsMocks(page);
      await page.goto('/compute');
      const load = page.getByRole('region', { name: 'Cluster load' });
      await expect(load).toBeVisible();
      await expect(load.getByText('3 running, 1 waiting on the cluster')).toBeVisible();
      await expect(load.getByText('Compute jobs run here')).toBeVisible();
      await expect(page.getByRole('meter', { name: 'Memory on sleipnir', exact: true })).toHaveAttribute('aria-valuenow', '79');
      await expect(load.getByText('1 of 2 GPUs in use')).toBeVisible();
      await expect(load.getByText('2 of 2 in use')).toBeVisible();
      const loadBox = await load.boundingBox();
      const listBox = await page.getByRole('heading', { name: 'Your jobs' }).boundingBox();
      expect((loadBox?.y ?? 0) + (loadBox?.height ?? 0)).toBeLessThanOrEqual(listBox?.y ?? 0);
      expect(await horizontalOverflow(page)).toBe(0);
      expect(await load.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
    });
  }

  test('a drained node says it takes no jobs', async ({ page }) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    broker.cluster = CLUSTER_DRAINED;
    await page.goto('/compute');
    const load = page.getByRole('region', { name: 'Cluster load' });
    await expect(load.getByText('draining, not taking jobs')).toBeVisible();
    await expect(page.getByRole('meter', { name: 'CPUs on sleipnir', exact: true })).toHaveAttribute('aria-valuenow', '0');
    await expect(load.getByText('1 running, 2 waiting on the cluster')).toBeVisible();
  });

  test('the cluster load stays off the form, and out of sight when the backend has no endpoint', async ({ page }) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    await page.goto('/compute/new');
    await expect(page.getByRole('heading', { name: 'New job' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Cluster load' })).toHaveCount(0);

    broker.cluster = null;
    const asked = page.waitForResponse('**/api/jobs/cluster');
    await page.getByRole('link', { name: /All jobs/ }).click();
    expect((await asked).status()).toBe(404);
    await expect(page.getByText('No jobs yet. Start one with New job.')).toBeVisible();
    await expect(page.getByRole('region', { name: 'Cluster load' })).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
  });

  test('the Knowledge page links to Compute from lg up, and its header still fits at md', async ({ page }) => {
    await installMocks(page);
    await installJobsMocks(page);
    await page.setViewportSize({ width: 768, height: 900 });
    await page.goto('/knowledge');
    await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
    await expect(page.locator('header').getByRole('link', { name: 'Compute', exact: true })).toBeHidden();
    expect(await headerOverflow(page)).toBe(0);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.locator('header').getByRole('link', { name: 'Compute', exact: true }).click();
    await expect(page).toHaveURL(/\/compute$/);
  });

  test('without the jobs service answering options, the entry stays hidden', async ({ page }) => {
    await installMocks(page);
    await page.route('**/api/jobs/options', (route) => route.fulfill({
      status: 403, contentType: 'application/json',
      body: JSON.stringify({ detail: { error: { code: 'jobs_disabled', message: 'Jobs are not enabled for you.' } } }),
    }));
    const asked = page.waitForResponse('**/api/jobs/options');
    await page.goto('/');
    await asked;
    await expect(page.getByRole('link', { name: 'New chat' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Compute', exact: true })).toHaveCount(0);
  });
});
