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
