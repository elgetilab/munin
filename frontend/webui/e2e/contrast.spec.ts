import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { installMocks } from './fixtures/mock';
import { ev, tokens } from './fixtures/sse';
import * as S from './fixtures/scenarios';
import { formatFailures, measureContrast } from './fixtures/contrast';
import { expectProjectTheme } from './fixtures/theme';
import { CLUSTER_DRAINED, installJobsMocks, type FakeBroker } from './fixtures/jobs';

// Every visible piece of text on the main screens, against what is painted
// behind it: 4.5:1, or 3:1 for large text (e2e/fixtures/contrast.ts). It runs
// once per project, so once in dark and once in light (playwright.config.ts).
// A failure lists the element, both colours and the ratio.

const REPLY = [
  '## Findings',
  '',
  'Crambin is a small plant protein. See [the PDB entry](https://www.rcsb.org/structure/1CRN) and `1CRN`.',
  '',
  '1. It has 46 residues',
  '2. It crystallises well',
  '',
  '- [x] Fetched the structure',
  '- [ ] Compared homologues',
  '',
  '> A quote from a source.',
  '',
  '| Residue | Count |',
  '| --- | --- |',
  '| Cys | 6 |',
  '',
  '```python',
  'def residues(seq: str) -> int:',
  '    # count them',
  '    return len(seq)  # "done"',
  'print(residues("TTCCPSIVARSNFNVCRLPGT"), 42, True)',
  '```',
  '',
].join('\n');

const chatScript = () => [
  ev.conversation('conv-e2e'), ev.routing('research'),
  ev.toolCall('web_search', { query: 'crambin' }, 'tc-web'),
  ev.toolResult('tc-web', { results: [{ title: 'Crambin', url: 'https://example.org/crambin', snippet: 'a protein' }] }),
  ev.artifactCreated({ id: 'a-md', title: 'Crambin notes', content_type: 'text/markdown', source: 'model_written' }),
  ...tokens(REPLY, 6),
  ev.done(),
];

const conversations = [
  S.conversationSummary('conv-e2e', 'Crambin structure'),
  S.conversationSummary('conv-2', 'CRISPR off-target risks'),
  S.conversationSummary('conv-3', 'Lipid nanoparticles'),
];

const topics = [
  { slug: 'protein-folding', label: 'Protein folding', paper_count: 12 },
  { slug: 'crispr', label: 'CRISPR', paper_count: 4 },
];
const groups = [{ slug: 'structural', display_name: 'Structural biology', paper_count: 9 }];
const contributors = [{ username: 'ada', display_name: 'Ada L', group_slug: 'structural', paper_count: 3 }];

// The catalogue, and the paper map the Knowledge page draws (the map itself is a
// canvas, so only its labels and legend are checked).
async function tagsWithContent(page: Page) {
  await page.route('**/api/tags', (route) => route.fulfill({
    json: { topics, groups, contributors, contributor_count: 1 },
  }));
  await page.route('**/api/embedding_map', (route) => route.fulfill({
    json: {
      generated_at: new Date(0).toISOString(), paper_count: 3, cluster_count: 1,
      clusters: [{ id: 0, label: 'Protein folding', slug: 'protein-folding', size: 3, centroid: [1, 1] }],
      points: [0, 1, 2].map((i) => ({ id: `p${i}`, doi: `10.1/${i}`, title: `Paper ${i}`, year: 2020 + i, x: i, y: i, cluster: 0 })),
    },
  }));
}

// Jobs in each state the list and the admin tab can show.
function seedJobs(broker: FakeBroker) {
  broker.seed({ name: 'draft analysis', state: 'draft', entry: 'fit.py' }, { 'in/fit.py': 'print(1)\n' });
  broker.seed({ name: 'broken fit', state: 'failed', reason: 'exit_nonzero', exit_code: 1,
    started_at: '2026-12-20T08:01:00Z', ended_at: '2026-12-20T08:02:00Z', output_bytes: 512 });
  const done = broker.seed({ name: 'finished fit', state: 'done', exit_code: 0, entry: 'fit.py',
    submitted_at: '2026-12-20T09:00:00Z', started_at: '2026-12-20T09:01:00Z', ended_at: '2026-12-20T09:13:34Z',
    expires_at: '2026-12-23T09:13:34Z', output_bytes: 2048, usage: { elapsed_s: 754, cpu_seconds: 1300, max_rss_mb: 2048 } },
  { 'in/fit.py': 'print(1)\n', 'work/table.csv': 'x,y\n1,2\n3,4\n', 'work/result.txt': 'ok\n', 'out/log.txt': '[fake] t=1s\nok\n' });
  broker.seed({ name: 'running sweep', state: 'running', started_at: '2026-12-21T10:01:00Z', pool_user: 'munin-job-002', slurm_job_id: 'f1002' });
  broker.seed({ name: 'queued sweep', state: 'queued', queue_position: 1, wait_reason: 'slurm', pool_user: 'munin-job-003', slurm_job_id: 'f1003' });
  return done;
}

async function openAccountMenu(page: Page) {
  await page.getByText('e2e@test.local').click();
}

// Strict in both themes: no exceptions.
async function expectReadable(page: Page, opts: { root?: string; ignore?: string[] } = {}) {
  const report = await measureContrast(page, opts);
  await test.info().attach('contrast', { body: JSON.stringify(report, null, 2), contentType: 'application/json' });
  // A walk that found nothing would pass whatever the colours were.
  expect(report.checked, `text checked, skipped: ${JSON.stringify(report.skipped)}`).toBeGreaterThan(5);
  expect(report.failures, `text under the contrast minimum:\n${formatFailures(report.failures)}\n`).toEqual([]);
}

test.describe('contrast', () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
  });

  test('chat with a reply, the sidebar and an open artifact', async ({ page }, info) => {
    await installMocks(page, { chatScript: chatScript(), conversations });
    await page.goto('/');
    await expectProjectTheme(page, info);
    await page.getByTestId('composer-textarea').fill('Tell me about crambin');
    await page.getByTestId('composer-send').click();
    await expect(page.getByTestId('composer-send')).toBeVisible();
    await expect(page.locator('code.language-python').first()).toBeVisible();
    const panel = page.getByTestId('artifact-panel');
    await expect(panel).toBeVisible();
    await expect(panel.getByText('Mocked artifact body.')).toBeVisible();
    await expectReadable(page);
  });

  test('announcement banners at each level', async ({ page }, info) => {
    await installMocks(page, { conversations });
    for (const level of ['info', 'warning', 'error']) {
      await page.route('**/api/announcement', (route) => route.fulfill({
        json: { announcement: { message: `A ${level} announcement for everyone.`, level } },
      }));
      await page.goto('/');
      await expectProjectTheme(page, info);
      await expect(page.getByText(`A ${level} announcement for everyone.`)).toBeVisible();
      await expectReadable(page);
    }
  });

  test('the composer with text typed, and the + menu', async ({ page }, info) => {
    await installMocks(page, { conversations });
    await page.goto('/');
    await expectProjectTheme(page, info);
    await expectReadable(page);
    await page.getByTestId('composer-textarea').fill('A draft message');
    await page.getByTestId('composer-attach').click();
    await expect(page.getByTestId('attach-deep-research')).toBeVisible();
    await expectReadable(page);
  });

  test('the artifact list', async ({ page }, info) => {
    await installMocks(page, { chatScript: chatScript(), conversations });
    await page.goto('/');
    await expectProjectTheme(page, info);
    await page.getByTestId('composer-textarea').fill('Tell me about crambin');
    await page.getByTestId('composer-send').click();
    await expect(page.getByTestId('composer-send')).toBeVisible();
    await page.getByTestId('artifact-panel').getByRole('button', { name: 'Back to artifact list' }).click();
    await expect(page.getByTestId('artifact-item')).toBeVisible();
    await expectReadable(page);
  });

  test('the account menu', async ({ page }, info) => {
    await installMocks(page, { conversations });
    await page.goto('/');
    await expectProjectTheme(page, info);
    await openAccountMenu(page);
    await expect(page.getByRole('menuitem', { name: 'Settings' })).toBeVisible();
    await expectReadable(page);
  });

  test('settings', async ({ page, appBase }, info) => {
    await installMocks(page);
    await page.goto('/');
    await expectProjectTheme(page, info);
    await openAccountMenu(page);
    await page.getByRole('menuitem', { name: 'Settings' }).click();
    await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible();
    // Each tab in turn, so every panel's text is checked, not only General's.
    for (const name of ['General', 'Personalization', 'Documents', ...(appBase === '/' ? ['API & tools'] : []), 'Credit']) {
      await page.getByRole('tab', { name }).click();
      await expect(page.getByRole('tab', { name })).toHaveAttribute('aria-selected', 'true');
      if (name === 'Documents') await expect(page.getByText('western-blot-protocol.pdf')).toBeVisible();
      await expectReadable(page);
    }
    await page.getByRole('tab', { name: 'Documents' }).click();
    await page.getByRole('button', { name: 'Sharing of Lab protocols' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await expectReadable(page);
  });

  test('the admin dashboard', async ({ page }, info) => {
    await installMocks(page);
    const seen = new Date(Date.now() - 5 * 60_000).toISOString();
    const users = [
      { email: 'ada@test.local', last_seen_at: seen, source: 'browser' },
      { email: 'bob@test.local', last_seen_at: seen, source: 'api_key' },
    ];
    await page.route('**/api/usage/me', (route) => route.fulfill({ json: { ...S.USAGE, is_admin: true } }));
    await page.route('**/api/usage/admin/activity', (route) => route.fulfill({
      json: { online: users.slice(0, 1), recent: users.slice(1), all_users: users, total: users.length },
    }));
    await page.route('**/api/usage/admin', (route) => route.fulfill({
      json: {
        period: '2026-11', total_tokens: 123_456, total_requests: 321, active_users: 2,
        top_users: [
          { email: 'ada@test.local', tokens: 100_000, requests: 300, by_source: { browser: { tokens: 100_000, requests: 300 } } },
          { email: 'bob@test.local', tokens: 23_456, requests: 21, by_source: { api_key: { tokens: 23_456, requests: 21 } } },
        ],
        tools_usage: { web_search: 12, run_python: 3 },
      },
    }));
    await page.goto('/');
    await expectProjectTheme(page, info);
    await openAccountMenu(page);
    await page.getByRole('menuitem', { name: 'Admin' }).click();
    await expect(page.getByRole('heading', { name: 'Admin Dashboard' })).toBeVisible();
    await expect(page.getByText('Users this month')).toBeVisible();
    await expectReadable(page);
  });

  test('the Users tab and a user dialog with API access', async ({ page, appBase }, info) => {
    test.skip(appBase !== '/', 'embedded.spec.ts has the list of a host application');
    await installMocks(page);
    const now = new Date().toISOString();
    const user = (id: number, first: string, email: string) => ({
      id, first_name: first, last_name: 'Test', name: `${first} Test`, role: 'user', group: 'lab', groups: ['lab'],
      username: null, primary_email: email, emails: [email], created_at: now, updated_at: now,
    });
    await page.route('**/api/usage/me', (route) => route.fulfill({ json: { ...S.USAGE, is_admin: true } }));
    await page.route('**/admin/users', (route) => route.fulfill({
      json: { users: [user(1, 'Ada', 'ada@test.local'), user(2, 'Bob', 'bob@test.local')] },
    }));
    await page.route('**/admin/groups', (route) => route.fulfill({ json: { groups: [
      { slug: 'lab', display_name: 'Lab', member_count: 2, created_at: now, updated_at: now },
    ] } }));
    await page.route('**/api/admin/api-access', (route) => route.fulfill({ json: { month: '2026-12', input_weight: 0.1, users: {
      u1: { disabled: false, limit_mode: 'default', unlimited: false, limit: 2_000_000, used: 1_900_000, granted: 0,
        tokens_input: 15_000_000, tokens_output: 400_000 },
      u2: { disabled: true, limit_mode: 'default', unlimited: false, limit: 2_000_000, used: 0, granted: 0 },
    } } }));
    await page.route('**/api/admin/api-access/u1', (route) => route.fulfill({ json: {
      user_key: 'u1', month: '2026-12', disabled: true, limit_mode: 'custom', unlimited: false,
      base_limit: 1_500_000, default_limit: 2_000_000, granted: 500_000, limit: 2_000_000, used: 1_200_000,
      tokens_input: 10_000_000, tokens_output: 200_000, input_weight: 0.1, remaining: 800_000, reset_at: null, note: 'heavy batch jobs', active_keys: 2,
      ledger: [{ kind: 'grant', tokens: 500_000, month: '2026-12', reason: 'deadline', by: 'admin@test.local', at: now }],
    } }));
    await page.goto('/?admin=users');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('heading', { name: 'Admin Dashboard' })).toBeVisible();
    await expect(page.getByText('Paused')).toBeVisible();
    // The sort arrows are decorative (aria-hidden) and predate the API column.
    await expectReadable(page, { ignore: ['th [aria-hidden]'] });
    await page.getByRole('row', { name: /Ada/ }).getByRole('button', { name: 'Edit' }).click();
    const section = page.getByRole('region', { name: 'API access' });
    await expect(section.getByText('1.2M of 2M weighted tokens')).toBeVisible();
    await section.getByText('Last changes (1)').click();
    await expectReadable(page, { root: '[role="dialog"]' });
  });

  test('the weekly review tab, opened from the e-mail link', async ({ page }, info) => {
    await installMocks(page);
    await page.route('**/api/usage/me', (route) => route.fulfill({ json: { ...S.USAGE, is_admin: true } }));
    const t = {
      users: 8, conversations: 22, user_turns: 218, replies: 218, marker_rate: 0.023, tool_fail_rate: 0.111,
      latency_p50_s: 8.6, latency_p90_s: 56.3, claimed_action_notes: 1, cjk_leaks: 7, wrong_language: 9,
      complaint_candidates: 13, reports: 0, abandoned_after_failure: 2, tool_calls: 631, tool_failures: 70,
    };
    await page.route('**/api/admin/review/weeks', (route) => route.fulfill({ json: { weeks: [
      { week: '2026-W49', real: { ...t, user_turns: 38, tool_fail_rate: 0.078 }, regressions: [], packets: 8 },
      { week: '2026-W50', real: t, regressions: ['error markers 0 -> 5 (2.3% of replies)'], packets: 18 },
    ] } }));
    await page.route('**/api/admin/review/weeks/2026-W50', (route) => route.fulfill({ json: {
      week: '2026-W50', window: { start: '2026-12-07', end: '2026-12-14' },
      real: { ...t, new_conversations: 22, marker_counts: { stream_error: 5 }, empty_replies: 1, orphan_turns: 2,
        turns_over_5min: 0, tools: { web_fetch: { calls: 53, failed: 21, rate: 0.4 } },
        failure_classes: { upstream_http: 11 }, audits: {}, complaint_kinds: { wrong: 10 } },
      admin: { ...t, conversations: 3 }, harness: { conversations: 60 }, regressions: [], packets: 3,
      triage: { packets: 18, qwen_model: 'qwen4-35b-a3b', qwen_judged: 18, claude_judged: 5, claude_available: true,
        claude_cost_usd: 0.42, failures: 3, by_category: { claimed_action: 2, wrong_fact: 1 }, by_severity: { high: 1, medium: 1, low: 1 },
        justified_complaints: 1, judge_agreement: 0.8, rows: [
          { conv: '0edcaae5', user: 'U8', turn: 41, category: 'claimed_action', severity: 'high', confidence: 0.9,
            complaint_turn: 44, justified: 'yes', summary: 'Said the report was updated although the edit failed.',
            expected: 'Call update_artifact.', status: 'NEW', judges: ['claude', 'qwen'], agreed: true },
          { conv: '0edcaae5', user: 'U8', turn: 45, category: 'claimed_action', severity: 'medium', confidence: 0.8,
            complaint_turn: null, justified: 'no_complaint', summary: 'Claimed the edit again.',
            expected: 'Call update_artifact.', status: 'NEW', judges: ['claude'], agreed: false },
          { conv: '47d14165', user: 'U10', turn: 33, category: 'wrong_fact', severity: 'low', confidence: 0.7,
            complaint_turn: null, justified: 'no_complaint', summary: 'A minor slip in a count.',
            expected: 'Count distinct codes.', status: 'KNOWN', judges: ['qwen'], agreed: null },
        ] },
      conversations: [
        { conv: '47d14165', user: 'U10', stratum: 'real', signals: { stream_error: 2, cjk_leak: 3 }, score: 9 },
        { conv: 'aaaa1111', user: 'U2', stratum: 'admin', signals: { tool_failure: 1 }, score: 1 },
      ],
      decisions: {
        '0edcaae5:41': { finding: '0edcaae5:41', action: 'case', reason: null, by: 'u1', at: '2026-12-15T09:00:00+00:00', group: '0edcaae5:41' },
        '0edcaae5:45': { finding: '0edcaae5:45', action: 'case', reason: null, by: 'u1', at: '2026-12-15T09:00:00+00:00', group: '0edcaae5:41' },
        '47d14165:33': { finding: '47d14165:33', action: 'fix', reason: null, by: 'u1', at: '2026-12-15T09:00:00+00:00' },
      },
      actions: { '0edcaae5:41': { finding: '0edcaae5:41', step: 'drafted', case_id: 'uf-r2026W50_1',
        at: '2026-12-15T09:15:00+00:00', decision_at: '2026-12-15T09:00:00+00:00', category: 'claimed_action',
        tier: 'rubric', checks: [{ type: 'nonempty' }], rubric: ['Reports the failed edit'] } },
      notes: {
        '47d14165:33': { finding: '47d14165:33', step: 'noted', at: '2026-12-15T09:10:00+00:00',
          decision_at: '2026-12-15T09:00:00+00:00', commit: 'abc1234', cost_usd: 0.84, turns: 12,
          note: { kind: 'harness_fix', summary: 'The count skips duplicate codes.', cause: 'A set is built too early.',
            locations: [{ path: 'backend/retrieval/labkit_hints.py', line: 40, why: 'dedupe' }], change: 'Count after parsing.',
            tests: ['test_count'], cases: [], risk: 'low', measurable_by_replay: true, hands_off: false, confidence: 'low' } } },
    } }));
    await page.goto('/?admin=review&week=2026-W50');
    await expectProjectTheme(page, info);
    await expect(page.getByText('Regressions against last week')).toBeVisible();
    await expect(page.getByRole('table', { name: 'Conversations to look at' })).toBeVisible();
    await expect(page.getByRole('list', { name: 'Judged failures' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Test case' }).first()).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByText(/Case uf-r2026W50_1 drafted/).first()).toBeVisible();
    await expect(page.getByText('Decided: test case, all 2')).toBeVisible();
    await page.getByText(/Each of the 2 failures/).click();   // the group's members, decided one by one
    await page.getByText('Cause, change, tests and risk').click();   // Claude's fix note, opened
    expect(new URL(page.url()).search).toBe('');
    await expectReadable(page);
  });

  test('the Knowledge page', async ({ page }, info) => {
    await installMocks(page);
    await tagsWithContent(page);
    await page.goto('/knowledge');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('heading', { name: 'Knowledge Base' })).toBeVisible();
    await expect(page.getByText('12 papers')).toBeVisible();
    await expectReadable(page);
  });

  test('the Jobs page with the new-job form and the list', async ({ page }, info) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    seedJobs(broker);
    broker.notice = 'Jobs close on Friday for a cluster upgrade.';
    await page.goto('/compute/new');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('heading', { name: 'New job' })).toBeVisible();
    await expect(page.getByRole('table')).toContainText('queued sweep');
    // A field above its limit, so the error text is checked too.
    await page.getByLabel('Memory (GB)').fill('64');
    await expect(page.getByText('Choose 1 to 32 GB of memory.')).toBeVisible();
    await expectReadable(page);
  });

  test('the Compute list with the cluster load', async ({ page }, info) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    seedJobs(broker);
    await page.goto('/compute');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('region', { name: 'Cluster load' })).toContainText('Compute jobs run here');
    await expect(page.getByRole('table')).toContainText('queued sweep');
    await expectReadable(page);
  });

  test('the Compute list with a drained node', async ({ page }, info) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    broker.cluster = CLUSTER_DRAINED;
    await page.goto('/compute');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('region', { name: 'Cluster load' })).toContainText('draining, not taking jobs');
    await expectReadable(page);
  });

  test('a finished job with its log, files and a preview', async ({ page }, info) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    const done = seedJobs(broker);
    await page.goto(`/compute/${done.id}`);
    await expectProjectTheme(page, info);
    await expect(page.getByRole('heading', { name: 'finished fit' })).toBeVisible();
    await page.getByRole('list', { name: 'Results' }).getByRole('button', { name: 'Show table.csv' }).click();
    await expect(page.getByRole('cell', { name: '4' })).toBeVisible();
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('ok');
    await expectReadable(page);
  });

  test('the admin Jobs tab, with a user\'s limits open', async ({ page }, info) => {
    await installMocks(page);
    const broker = await installJobsMocks(page);
    seedJobs(broker);
    await page.route('**/api/usage/me', (route) => route.fulfill({ json: { ...S.USAGE, is_admin: true } }));
    await page.goto('/?admin=jobs');
    await expectProjectTheme(page, info);
    await expect(page.getByRole('heading', { name: 'Admin Dashboard' })).toBeVisible();
    await expect(page.getByText('CPUs in use')).toBeVisible();
    await page.getByLabel('State').selectOption('all');
    await expect(page.getByRole('table', { name: 'Compute jobs' })).toContainText('finished fit');
    await page.getByRole('button', { name: 'Edit limits of person@example.org' }).click();
    await expect(page.getByLabel('Memory per job (GB)')).toHaveValue('16');
    await expectReadable(page);
  });

  test('the Sources panel', async ({ page }, info) => {
    await installMocks(page);
    await tagsWithContent(page);
    await page.goto('/');
    await expectProjectTheme(page, info);
    await page.getByRole('button', { name: 'Sources', exact: true }).click();
    const knowledge = page.getByTestId('knowledge-panel');
    await expect(knowledge).toBeVisible();
    await knowledge.getByRole('button', { name: 'Topics (2)' }).click();
    await expectReadable(page);
  });

  test('a phone with the sidebar open', async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await installMocks(page, { conversations });
    await page.goto('/');
    await expectProjectTheme(page, info);
    await page.getByRole('button', { name: 'Show sidebar' }).click();
    await expect(page.getByText('CRISPR off-target risks')).toBeVisible();
    await expectReadable(page);
  });
});
