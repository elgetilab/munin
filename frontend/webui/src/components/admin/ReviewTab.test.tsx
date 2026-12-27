import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { cloneElement } from 'react';
import type { ReactElement } from 'react';
import { server } from '../../test/msw-server';
import { ReviewTab } from './ReviewTab';
import { takeAdminDeepLink } from '../../lib/adminLink';

// jsdom measures every element as 0 by 0; a fixed size lets the charts draw.
vi.mock('recharts', async importOriginal => {
  const actual = await importOriginal<typeof import('recharts')>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width?: number; height?: number }> }) =>
      cloneElement(children, { width: 400, height: 200 }),
  };
});

const trend = (users: number, turns: number, tf: number) => ({
  users, conversations: 10, user_turns: turns, replies: turns, marker_rate: 0.01, tool_fail_rate: tf,
  latency_p50_s: 9, latency_p90_s: 40, claimed_action_notes: 0, cjk_leaks: 1, wrong_language: 0,
  complaint_candidates: 3, reports: 0, abandoned_after_failure: 0, tool_calls: 100, tool_failures: 10,
});

const WEEKS = {
  weeks: [
    { week: '2026-W49', real: trend(8, 38, 0.078), regressions: [], packets: 8 },
    { week: '2026-W50', real: trend(8, 218, 0.111), regressions: ['error markers 0 -> 5 (2.3% of replies)'], packets: 18 },
  ],
};

const week = (w: string) => ({
  week: w,
  window: { start: '2026-12-07', end: '2026-12-14' },
  real: {
    ...trend(8, 218, 0.111), new_conversations: 22, marker_counts: { stream_error: 5 }, empty_replies: 1,
    orphan_turns: 2, turns_over_5min: 0,
    tools: { web_fetch: { calls: 53, failed: 21, rate: 0.4 }, search: { calls: 40, failed: 0, rate: 0 } },
    failure_classes: { upstream_http: 11, url_allowlist: 10 }, audits: {}, complaint_kinds: { wrong: 3 },
  },
  admin: { ...trend(1, 5, 0), conversations: 3 },
  harness: { conversations: 60 },
  regressions: [],
  packets: 3,
  conversations: [
    { conv: '47d14165', user: 'U10', stratum: 'real', signals: { stream_error: 2, cjk_leak: 3 }, score: 9 },
    { conv: '0edcaae5', user: 'U8', stratum: 'real', signals: { complaint_candidate: 1 }, score: 2 },
    { conv: 'aaaa1111', user: 'U2', stratum: 'admin', signals: { tool_failure: 1 }, score: 1 },
  ],
  triage: w === '2026-W49' ? null : {
    packets: 18, qwen_model: 'qwen4-35b-a3b', qwen_judged: 18, claude_judged: 5, claude_available: true,
    claude_cost_usd: 0.42, failures: 2, by_category: { claimed_action: 1, wrong_fact: 1 },
    by_severity: { high: 1, medium: 1 }, justified_complaints: 1, judge_agreement: 0.8,
    rows: [
      { conv: '0edcaae5', user: 'U8', turn: 41, category: 'claimed_action', severity: 'high', confidence: 0.9,
        complaint_turn: 44, justified: 'yes', summary: 'Said the report was updated although the edit failed.',
        expected: 'Call update_artifact and report the result.', status: 'NEW', judges: ['claude', 'qwen'], agreed: true },
      { conv: '47d14165', user: 'U10', turn: 33, category: 'wrong_fact', severity: 'medium', confidence: 0.7,
        complaint_turn: null, justified: 'no_complaint', summary: 'Counted patients wrongly from the table.',
        expected: 'Count distinct patient codes.', status: 'KNOWN', judges: ['qwen'], agreed: false },
    ],
  },
});

function mockReview(onWeek?: (w: string) => void) {
  server.use(
    http.get('/api/admin/review/weeks', () => HttpResponse.json(WEEKS)),
    http.get('/api/admin/review/weeks/:week', ({ params }) => {
      onWeek?.(params.week as string);
      return HttpResponse.json(week(params.week as string));
    }),
  );
}

describe('ReviewTab', () => {
  it('opens on the latest week with its numbers, regressions and conversations', async () => {
    const asked: string[] = [];
    mockReview(w => asked.push(w));
    render(<ReviewTab />);
    expect(await screen.findByText('Regressions against last week')).toBeInTheDocument();
    expect(screen.getByText('error markers 0 -> 5 (2.3% of replies)')).toBeInTheDocument();
    expect(screen.getByText('11.1%')).toBeInTheDocument();          // tool failure tile
    expect(screen.getByText('+3.3 pts vs last week')).toBeInTheDocument();
    const table = await screen.findByRole('table', { name: 'Conversations to look at' });
    expect(within(table).getByText('47d14165')).toBeInTheDocument();
    expect(within(table).getByText('CJK characters ×3')).toBeInTheDocument();
    expect(within(table).queryByText('aaaa1111')).not.toBeInTheDocument(); // admin is apart
    expect(asked).toEqual(['2026-W50']);
  });

  it('opens on the week from the deep link, and switches weeks', async () => {
    const asked: string[] = [];
    mockReview(w => asked.push(w));
    render(<ReviewTab initialWeek="2026-W49" />);
    await screen.findByRole('table', { name: 'Conversations to look at' });
    expect(asked).toEqual(['2026-W49']);
    await userEvent.selectOptions(screen.getByLabelText('Week'), '2026-W50');
    await waitFor(() => expect(asked).toEqual(['2026-W49', '2026-W50']));
  });

  it('draws the trend and tool charts', async () => {
    mockReview();
    const { container } = render(<ReviewTab />);
    await screen.findByText('Calls per tool, failed and succeeded');
    for (const t of ['Activity per week', 'Failure rates', 'Turn time (seconds)', 'Quality signals per week', 'Why calls failed']) {
      expect(screen.getByText(t)).toBeInTheDocument();
    }
    expect(container.querySelectorAll('svg.recharts-surface').length).toBeGreaterThanOrEqual(6);
  });

  it('lists the judged failures with both verdicts, and says when a week was not judged', async () => {
    mockReview();
    render(<ReviewTab />);
    const list = await screen.findByRole('list', { name: 'Judged failures' });
    expect(within(list).getByText('Said the report was updated although the edit failed.')).toBeInTheDocument();
    expect(within(list).getByText('Claude + Qwen4, agree')).toBeInTheDocument();
    expect(within(list).getByText('complaint justified')).toBeInTheDocument();
    expect(within(list).getByText('Qwen4, differ')).toBeInTheDocument();
    expect(screen.getByText(/Claude judged 5 again, agreeing on 80%/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText('Week'), '2026-W49');
    expect(await screen.findByText('This week was not judged (counted only).')).toBeInTheDocument();
  });

  it('says when there is no review yet', async () => {
    server.use(http.get('/api/admin/review/weeks', () => HttpResponse.json({ weeks: [] })));
    render(<ReviewTab />);
    expect(await screen.findByText(/No review yet/)).toBeInTheDocument();
  });

  it('shows the error and retries', async () => {
    let fail = true;
    server.use(http.get('/api/admin/review/weeks', () => (fail
      ? HttpResponse.json({ error: { message: 'Admin role required' } }, { status: 403 })
      : HttpResponse.json(WEEKS))));
    render(<ReviewTab />);
    expect(await screen.findByText(/Admin role required/)).toBeInTheDocument();
    fail = false;
    mockReview();
    await userEvent.click(screen.getByRole('button', { name: /try again|retry/i }));
    expect(await screen.findByText('Regressions against last week')).toBeInTheDocument();
  });
});

describe('ReviewTab decisions', () => {
  const decided = (extra: Record<string, unknown>) => {
    const w = week('2026-W50');
    return { ...w, ...extra };
  };

  function mockDecisions(weekBody: Record<string, unknown>, posted: unknown[] = []) {
    let weekCalls = 0;
    server.use(
      http.get('/api/admin/review/weeks', () => {
        weekCalls += 1;
        return HttpResponse.json({
          weeks: [WEEKS.weeks[0], { ...WEEKS.weeks[1], failures: 2, undecided: 1 }],
          judges: { qwen: { kept: 3, wrong: 1 }, claude: { kept: 4, wrong: 0 } },
        });
      }),
      http.get('/api/admin/review/weeks/:week', () => HttpResponse.json(weekBody)),
      http.post('/api/admin/review/weeks/:week/decisions', async ({ request, params }) => {
        const body = (await request.json()) as { finding?: string; findings?: string[]; action: string; reason?: string; truth?: string };
        posted.push({ week: params.week, ...body });
        const ids = body.findings ?? [body.finding as string];
        const recs = ids.map(finding => ({
          finding, action: body.action, reason: body.reason ?? null, by: 'u1', at: '2026-12-15T10:00:00+00:00',
          ...(body.truth ? { truth: body.truth } : {}),
          ...(ids.length > 1 ? { group: ids[0] } : {}),
        }));
        return HttpResponse.json({ decision: recs[0], decisions: recs });
      }),
    );
    return { weekCalls: () => weekCalls };
  }

  it('records a test-case decision and shows that the worker will draft it', async () => {
    const posted: unknown[] = [];
    const calls = mockDecisions(decided({}), posted);
    render(<ReviewTab />);
    const group = await screen.findByRole('group', { name: 'Decision for 0edcaae5:41' });
    expect(screen.getByText('0 of 2 decided')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /2026-W50 \(regressions\) \(1 undecided\)/ })).toBeInTheDocument();
    const before = calls.weekCalls();
    await userEvent.click(within(group).getByRole('button', { name: 'Test case' }));
    expect(posted).toEqual([{ week: '2026-W50', finding: '0edcaae5:41', action: 'case' }]);
    expect(await screen.findByText('Decided: test case')).toBeInTheDocument();
    expect(screen.getByText('Waiting for the worker to draft a test case.')).toBeInTheDocument();
    expect(within(group).getByRole('button', { name: 'Test case' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('1 of 2 decided')).toBeInTheDocument();
    await waitFor(() => expect(calls.weekCalls()).toBeGreaterThan(before));
  });

  it('decides a conversation\'s repeated failure as one group, worst first', async () => {
    const w = week('2026-W50');
    const base = w.triage!.rows[0];
    const rows = [
      base,
      { ...base, id: '0edcaae5:45', turn: 45, severity: 'medium' as const, summary: 'again' },
      { ...base, id: '0edcaae5:49', turn: 49, severity: 'low' as const, summary: 'once more' },
      ...w.triage!.rows.slice(1),
    ];
    const posted: unknown[] = [];
    mockDecisions({ ...w, triage: { ...w.triage!, failures: rows.length, rows } }, posted);
    render(<ReviewTab />);
    const group = await screen.findByRole('group', { name: 'Decision for 0edcaae5/claimed_action' });
    expect(screen.getByText(/U8, 3 turns \(41, 45, 49\)/)).toBeInTheDocument();
    expect(screen.getByText('0 of 4 decided')).toBeInTheDocument();
    await userEvent.click(within(group).getByRole('button', { name: 'Test case' }));
    expect(posted).toEqual([{ week: '2026-W50', findings: ['0edcaae5:41', '0edcaae5:45', '0edcaae5:49'], action: 'case' }]);
    expect(await screen.findByText('Decided: test case, all 3')).toBeInTheDocument();
    expect(screen.getByText('3 of 4 decided')).toBeInTheDocument();
    // one member decided alone: the group no longer shows one decision
    await userEvent.click(screen.getByText(/Each of the 3 failures/));
    const one = screen.getByRole('group', { name: 'Decision for 0edcaae5:49' });
    await userEvent.click(within(one).getByRole('button', { name: 'Wrong finding' }));
    expect(await screen.findByText('3 of 3 decided, differently')).toBeInTheDocument();
    expect(within(group).getByRole('button', { name: 'Test case' })).toHaveAttribute('aria-pressed', 'false');
  });

  it("asks for a reason before 'known / won't fix'", async () => {
    const posted: unknown[] = [];
    mockDecisions(decided({}), posted);
    render(<ReviewTab />);
    const group = await screen.findByRole('group', { name: 'Decision for 47d14165:33' });
    await userEvent.click(within(group).getByRole('button', { name: "Known / won't fix" }));
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    expect(posted).toEqual([]);
    await userEvent.type(screen.getByLabelText('Reason for 47d14165:33'), 'tracked in TODO');
    await userEvent.click(save);
    expect(posted).toEqual([{ week: '2026-W50', finding: '47d14165:33', action: 'known', reason: 'tracked in TODO' }]);
    expect(await screen.findByText("Decided: known / won't fix (tracked in TODO)")).toBeInTheDocument();
  });

  it('saves verified facts with a test-case decision', async () => {
    const posted: unknown[] = [];
    mockDecisions(decided({}), posted);
    render(<ReviewTab />);
    const group = await screen.findByRole('group', { name: 'Decision for 47d14165:33' });
    await userEvent.click(within(group).getByRole('button', { name: 'Verified facts' }));
    const save = screen.getByRole('button', { name: 'Save as Test case' });
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText('Verified facts for 47d14165:33'), '  8-bit clips to 255  ');
    await userEvent.click(save);
    expect(posted).toEqual([{ week: '2026-W50', finding: '47d14165:33', action: 'case', truth: '8-bit clips to 255' }]);
    expect(await screen.findByText(/Decided: test case\s*, with verified facts/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Verified facts for 47d14165:33')).not.toBeInTheDocument();
    // Opening it again shows the saved facts, to edit.
    await userEvent.click(within(group).getByRole('button', { name: 'Verified facts' }));
    expect(screen.getByLabelText('Verified facts for 47d14165:33')).toHaveValue('8-bit clips to 255');
  });

  it('shows the worker steps, the case, the per-judge record and the undecided filter', async () => {
    const w = week('2026-W50');
    const rows = w.triage!.rows.map((r, i) => (i === 1
      ? { ...r, id: '47d14165:33', status: 'RECURRING', status_ref: '2026-W49 abcd1234:5' }
      : { ...r, id: '0edcaae5:41' }));
    mockDecisions({
      ...w,
      triage: { ...w.triage, rows },
      decisions: { '0edcaae5:41': { finding: '0edcaae5:41', action: 'case', reason: null, by: 'u1', at: '2026-12-15T09:00:00+00:00' } },
      actions: {
        '0edcaae5:41': {
          finding: '0edcaae5:41', step: 'promoted', case_id: 'uf-r2026W50_1', at: '2026-12-15T21:00:00+00:00',
          decision_at: '2026-12-15T09:00:00+00:00', category: 'claimed_action', tier: 'rubric',
          checks: [{ type: 'nonempty' }, { type: 'tool_used', name: 'update_artifact' }],
          rubric: ['Reports the failed edit instead of claiming success'], passes: 1, graded: 3, runs: 3,
        },
      },
    });
    render(<ReviewTab />);
    expect(await screen.findByText('Case uf-r2026W50_1 is in the case set; baseline 1 of 3 passed.')).toBeInTheDocument();
    expect(screen.getByText('Checks: nonempty; tool_used (name=update_artifact)')).toBeInTheDocument();
    expect(screen.getByText('Reports the failed edit instead of claiming success')).toBeInTheDocument();
    expect(screen.getByText('recurring kind (decided 2026-W49 abcd1234:5)')).toBeInTheDocument();
    expect(screen.getByText(/findings kept \(test case or fix\) per judge: Qwen4 3 of 4, Claude 4 of 4/)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText('Undecided only'));
    const list = screen.getByRole('list', { name: 'Judged failures' });
    expect(within(list).queryByText('Said the report was updated although the edit failed.')).not.toBeInTheDocument();
    expect(within(list).getByText('Counted patients wrongly from the table.')).toBeInTheDocument();
  });

  it("shows Claude's fix note, the wait before it, and a failed note", async () => {
    const w = week('2026-W50');
    const rows = w.triage!.rows.map((r, i) => ({ ...r, id: i === 0 ? '0edcaae5:41' : '47d14165:33' }));
    const fix = (finding: string) => ({ finding, action: 'fix' as const, reason: null, by: 'u1', at: '2026-12-15T09:00:00+00:00' });
    mockDecisions({
      ...w,
      triage: { ...w.triage, rows },
      decisions: { '0edcaae5:41': fix('0edcaae5:41'), '47d14165:33': fix('47d14165:33') },
      actions: {
        '0edcaae5:41': {
          finding: '0edcaae5:41', step: 'promoted', case_id: 'uf-r2026W50_1', at: '2026-12-15T21:00:00+00:00',
          decision_at: '2026-12-15T09:00:00+00:00', passes: 0, graded: 3, runs: 3,
        },
      },
      notes: {
        '0edcaae5:41': {
          finding: '0edcaae5:41', step: 'noted', at: '2026-12-15T09:10:00+00:00', decision_at: '2026-12-15T09:00:00+00:00',
          commit: 'abc1234', cost_usd: 0.84, turns: 12,
          note: {
            kind: 'harness_fix', summary: 'The edit failure never reaches the model.', cause: 'The tool result is replaced by ok.',
            locations: [{ path: 'backend/retrieval/chat_service.py', line: 120, why: 'error swallowed' }],
            change: 'Pass the error through.', tests: ['test_edit_error_surfaces'], cases: ['uf-r2026W50_1'],
            risk: 'Other tools share the wrapper.', measurable_by_replay: true, hands_off: false, confidence: 'medium',
          },
        },
        '47d14165:33': {
          finding: '47d14165:33', step: 'note_failed', at: '2026-12-15T09:10:00+00:00', decision_at: '2026-12-15T09:00:00+00:00',
          detail: 'budget of $1.50 used before a note was submitted',
        },
      },
    });
    render(<ReviewTab />);
    const note = await screen.findByRole('region', { name: 'Fix note for 0edcaae5:41' });
    expect(within(note).getByText(/The edit failure never reaches the model\./)).toBeInTheDocument();
    expect(within(note).getByText(/harness fix, medium confidence/)).toBeInTheDocument();
    await userEvent.click(within(note).getByText('Cause, change, tests and risk'));
    expect(within(note).getByText('backend/retrieval/chat_service.py:120')).toBeInTheDocument();
    expect(within(note).getByText(/uf-r2026W50_1/)).toBeInTheDocument();
    expect(within(note).getByText(/abc1234/)).toBeInTheDocument();
    expect(screen.getByText('No fix note: budget of $1.50 used before a note was submitted. Decide "Fix" again to retry.')).toBeInTheDocument();
    // a Fix keeps the failure as a test case too
    expect(screen.getByText('Case uf-r2026W50_1 is in the case set; baseline 0 of 3 passed.')).toBeInTheDocument();
    expect(screen.getByText('Waiting for the worker to draft a test case.')).toBeInTheDocument();
    // deciding Fix again: the old note is stale until the worker writes a new one
    const group = screen.getByRole('group', { name: 'Decision for 0edcaae5:41' });
    await userEvent.click(within(group).getByRole('button', { name: 'Fix' }));
    expect(await screen.findByText('Fix note: waiting for Claude to look into it (next worker pass, about 15 minutes).')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Fix note for 0edcaae5:41' })).not.toBeInTheDocument();
  });

  it('shows a failed decision', async () => {
    mockDecisions(decided({}));
    server.use(http.post('/api/admin/review/weeks/:week/decisions', () =>
      HttpResponse.json({ error: { message: 'no failure 0edcaae5:41 in 2026-W50' } }, { status: 404 })));
    render(<ReviewTab />);
    const group = await screen.findByRole('group', { name: 'Decision for 0edcaae5:41' });
    await userEvent.click(within(group).getByRole('button', { name: 'Wrong finding' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('no failure 0edcaae5:41 in 2026-W50');
  });
});

describe('takeAdminDeepLink', () => {
  afterEach(() => window.history.replaceState(null, '', '/'));

  it('reads the tab and week once and clears them from the address', () => {
    window.history.replaceState({ k: 1 }, '', '/c/abc?admin=review&week=2026-W50&x=1#h');
    expect(takeAdminDeepLink()).toEqual({ tab: 'review', week: '2026-W50' });
    expect(window.location.pathname + window.location.search + window.location.hash).toBe('/c/abc?x=1#h');
    expect(window.history.state).toEqual({ k: 1 });
    expect(takeAdminDeepLink()).toBeNull();
  });

  it('drops a malformed week or tab', () => {
    window.history.replaceState(null, '', '/?admin=review&week=../../x');
    expect(takeAdminDeepLink()).toEqual({ tab: 'review', week: null });
    window.history.replaceState(null, '', '/?admin=%3Cscript%3E');
    expect(takeAdminDeepLink()).toBeNull();
  });
});
