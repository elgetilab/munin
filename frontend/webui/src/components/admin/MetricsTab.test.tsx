import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MetricsTab } from './MetricsTab';
import {
  TIME_RANGES, formatMetricValue, formatSlotTick, formatSlotTitle, isAllEmpty, queryWindow, seriesToRows,
} from '../../lib/metricsSeries';
import { cloneElement } from 'react';
import type { ReactElement } from 'react';

// jsdom measures every element as 0 by 0, so the real ResponsiveContainer draws
// nothing. A fixed size lets one test look at the chart itself.
vi.mock('recharts', async importOriginal => {
  const actual = await importOriginal<typeof import('recharts')>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<{ width?: number; height?: number }> }) =>
      cloneElement(children, { width: 400, height: 200 }),
  };
});

/**
 * MetricsTab tests cover the pure transforms (seriesToRows,
 * queryWindow, the slot labels) and an end-to-end render that mocks one
 * /api/admin/metrics/query_range response per panel.
 *
 * recharts uses a ResponsiveContainer that measures the parent's
 * dimensions; in jsdom that's always 0. We don't try to assert on
 * the rendered chart pixels -- the chart just renders an SVG with
 * no data points and that's fine. What we DO assert is:
 *   - The panel titles all appear.
 *   - The fetch goes to the right URL with the right body shape.
 *   - Each panel's own "nothing happened" text shows when the response
 *     has no series.
 */


const range = (label: string) => TIME_RANGES.find(r => r.label === label)!;

describe('queryWindow', () => {
  // 14:07:30 local time.
  const now = new Date(2026, 11, 14, 14, 7, 30);

  it('ends at the end of the slot in progress, one point per slot', () => {
    const w = queryWindow(range('1h'), now);
    expect(new Date(w.end * 1000)).toEqual(new Date(2026, 11, 14, 14, 10, 0));
    expect(w.step).toBe(300);
    expect((w.end - w.start) / w.step + 1).toBe(12);
  });

  it('cuts every range into 12 to 30 slots', () => {
    for (const r of TIME_RANGES) {
      const w = queryWindow(r, now);
      const slots = (w.end - w.start) / w.step + 1;
      expect(slots).toBe(r.slots);
      expect(slots).toBeGreaterThanOrEqual(12);
      expect(slots).toBeLessThanOrEqual(30);
    }
  });

  it('ends 6-hour slots on a local 6-hour boundary and days at local midnight', () => {
    expect(new Date(queryWindow(range('7d'), now).end * 1000)).toEqual(new Date(2026, 11, 14, 18, 0, 0));
    expect(new Date(queryWindow(range('30d'), now).end * 1000)).toEqual(new Date(2026, 11, 15, 0, 0, 0));
    // 21:00 rolls over to the next midnight, not to 24:00 of the same day.
    expect(new Date(queryWindow(range('7d'), new Date(2026, 11, 14, 21, 0, 0)).end * 1000))
      .toEqual(new Date(2026, 11, 15, 0, 0, 0));
  });
});

describe('slot labels', () => {
  const ts = new Date(2026, 11, 8, 6, 0, 0).getTime() / 1000;

  it('shows the time for short ranges, the weekday for a week, the date for a month', () => {
    expect(formatSlotTick(ts, 900)).toBe('06:00');
    expect(formatSlotTick(ts, 21600)).toBe('Tue 06:00');
    expect(formatSlotTick(ts, 86400)).toBe('Dec 8');
  });

  it('names the whole slot, with its date, in the tooltip', () => {
    expect(formatSlotTitle(ts, 3600)).toBe('Dec 8, 06:00 to 07:00');
    expect(formatSlotTitle(ts, 86400)).toBe('Tue, Dec 8');
  });
});

describe('isAllEmpty', () => {
  it('treats zeros and gaps as nothing happening', () => {
    expect(isAllEmpty([{ time: 'a', a: 0 }, { time: 'b', a: null }], ['a'])).toBe(true);
    expect(isAllEmpty([{ time: 'a', a: 0 }, { time: 'b', a: 2 }], ['a'])).toBe(false);
    expect(isAllEmpty([], [])).toBe(true);
  });
});

describe('formatMetricValue', () => {
  // Under 18 per hour is under 0.005/s, which toFixed(2) showed as 0.00.
  it('keeps low traffic visible', () => {
    expect(formatMetricValue(0.0042)).toBe('0.0042');
    expect(formatMetricValue(0.00049)).toBe('0.00049');
  });

  it('shows ordinary values without padding, and large ones compactly', () => {
    expect(formatMetricValue(0)).toBe('0');
    expect(formatMetricValue(8)).toBe('8');
    expect(formatMetricValue(1.5)).toBe('1.5');
    expect(formatMetricValue(99.6)).toBe('100');
    expect(formatMetricValue(250)).toBe('250');
    expect(formatMetricValue(1500)).toBe('1.5k');
    expect(formatMetricValue(2_340_000)).toBe('2.34M');
  });
});

describe('seriesToRows', () => {
  it('groups multi-series by timestamp into recharts rows', () => {
    const series = [
      {
        metric: { purpose: 'chat_turn' },
        values: [
          [1700000000, '1'],
          [1700000015, '2'],
        ] as Array<[number, string]>,
      },
      {
        metric: { purpose: 'title' },
        values: [
          [1700000000, '0.1'],
          [1700000015, '0.2'],
        ] as Array<[number, string]>,
      },
    ];
    const { rows, names } = seriesToRows(series, 'purpose');
    expect(names).toEqual(['chat_turn', 'title']);
    expect(rows).toHaveLength(2);
    expect(rows[0].chat_turn).toBe(1);
    expect(rows[0].title).toBe(0.1);
    expect(rows[1].chat_turn).toBe(2);
    expect(rows[1].title).toBe(0.2);
  });

  it('fills missing values with null, not 0', () => {
    const series = [
      {
        metric: { purpose: 'a' },
        values: [
          [1, '1'],
          [3, '3'],
        ] as Array<[number, string]>,
      },
      {
        metric: { purpose: 'b' },
        values: [
          [2, '2'],
        ] as Array<[number, string]>,
      },
    ];
    const { rows } = seriesToRows(series, 'purpose');
    // 3 timestamps, each row has a/b that may be null
    expect(rows).toHaveLength(3);
    // At ts=1 b should be null; at ts=2 a should be null
    expect(rows[0].a).toBe(1);
    expect(rows[0].b).toBe(null);
    expect(rows[1].a).toBe(null);
    expect(rows[1].b).toBe(2);
    expect(rows[2].a).toBe(3);
    expect(rows[2].b).toBe(null);
  });

  it('gives every slot a row, even one with no data, labelled by the formatter', () => {
    const series = [
      { metric: { purpose: 'a' }, values: [[200, '5']] as Array<[number, string]> },
    ];
    const { rows } = seriesToRows(series, 'purpose', [100, 200, 300], ts => `t${ts}`);
    expect(rows.map(r => r.time)).toEqual(['t100', 't200', 't300']);
    expect(rows.map(r => r.a)).toEqual([null, 5, null]);
  });

  it('parses non-finite values as null', () => {
    const series = [
      {
        metric: { purpose: 'a' },
        values: [
          [1, 'NaN'],
          [2, '+Inf'],
        ] as Array<[number, string]>,
      },
    ];
    const { rows } = seriesToRows(series, 'purpose');
    expect(rows[0].a).toBe(null);
    // Infinity is finite-checked via Number.isFinite which excludes it
    expect(rows[1].a).toBe(null);
  });
});


describe('MetricsTab rendering', () => {
  it('renders all panel titles and dispatches one query_range per panel', async () => {
    const seenQueries: string[] = [];
    server.use(
      http.post('/api/admin/metrics/query_range', async ({ request }) => {
        const body = (await request.json()) as { query: string };
        seenQueries.push(body.query);
        return HttpResponse.json({
          status: 'success',
          data: { resultType: 'matrix', result: [] },
        });
      }),
    );

    render(<MetricsTab />);

    // Each panel renders its title; assert a representative subset
    // of the 10 panels.
    expect(await screen.findByText('vLLM calls by purpose')).toBeInTheDocument();
    expect(screen.getByText('vLLM outcomes')).toBeInTheDocument();
    expect(screen.getByText('vLLM latency p95 by purpose')).toBeInTheDocument();
    expect(screen.getByText('MCP tool calls (top 8)')).toBeInTheDocument();
    expect(screen.getByText('Phantom URLs')).toBeInTheDocument();

    // Wait for the round-trips: one POST per panel.
    await waitFor(() => {
      expect(seenQueries.length).toBe(10);
    });

    // The placeholders must have been substituted before send: the
    // default 6h range counts per 15 minutes and ranks over 6 hours.
    expect(seenQueries.every(q => !q.includes('$'))).toBe(true);
    expect(seenQueries).toContain('sum by (purpose) (increase(munin_vllm_request_total[15m]))');
    expect(seenQueries.some(q => q.includes('[6h] @ end()'))).toBe(true);
  });

  it('says nothing happened, per panel, when prometheus returns no series', async () => {
    server.use(
      http.post('/api/admin/metrics/query_range', () =>
        HttpResponse.json({
          status: 'success',
          data: { resultType: 'matrix', result: [] },
        })
      ),
    );

    render(<MetricsTab />);

    // A counter that never moved returns no series: no tool errors is good
    // news, not missing data.
    expect(await screen.findByText('No tool errors in this window.')).toBeInTheDocument();
    expect(screen.getByText('None caught in this window.')).toBeInTheDocument();
    expect(screen.getAllByText('No vLLM calls in this window.')).toHaveLength(3);
    expect(screen.queryByText('No data in this window.')).not.toBeInTheDocument();
  });

  it('says nothing happened when every slot is zero', async () => {
    server.use(
      http.post('/api/admin/metrics/query_range', () =>
        HttpResponse.json({
          status: 'success',
          data: { resultType: 'matrix', result: [{ metric: { name: 'search' }, values: [[1700000000, '0']] }] },
        })
      ),
    );
    render(<MetricsTab />);
    expect(await screen.findByText('No tool calls in this window.')).toBeInTheDocument();
  });

  it('draws a cache share of zero, and calls a missing one missing', async () => {
    let share: string | null = '0';
    server.use(
      http.post('/api/admin/metrics/query_range', async ({ request }) => {
        const { query } = (await request.json()) as { query: string };
        const result = query.includes('sum by (call)') && share !== null
          ? [{ metric: { call: 'later' }, values: [[1700000000, share]] }] : [];
        return HttpResponse.json({ status: 'success', data: { resultType: 'matrix', result } });
      }),
    );
    const { unmount } = render(<MetricsTab />);
    expect(await screen.findByText('later')).toBeInTheDocument();
    expect(screen.queryByText('No cache figures in this window.')).not.toBeInTheDocument();
    unmount();

    // No series, or 0/0 while nobody asked anything.
    for (share of [null, 'NaN']) {
      const view = render(<MetricsTab />);
      expect(await screen.findByText('No cache figures in this window.')).toBeInTheDocument();
      view.unmount();
    }
  });

  it('labels what each slot counts, in the slot size of the range', async () => {
    const user = userEvent.setup();
    render(<MetricsTab />);
    expect(await screen.findAllByText('calls per 15 min')).toHaveLength(3);
    expect(screen.getAllByText('tokens per 15 min')).toHaveLength(2);
    expect(screen.getByText('turns per 15 min')).toBeInTheDocument();
    expect(screen.getByText('errors per 15 min')).toBeInTheDocument();
    expect(screen.getByText('URLs per 15 min')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '30d' }));
    expect(await screen.findAllByText('calls per day')).toHaveLength(3);
  });

  it('shows one banner, not one per panel, when every panel fails the same way', async () => {
    server.use(
      http.post('/api/admin/metrics/query_range', () =>
        HttpResponse.json(
          { error: { message: 'parse error: bad PromQL' } },
          { status: 400 }
        )
      ),
    );

    render(<MetricsTab />);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('All charts failed to load: parse error: bad PromQL');
    });
    expect(screen.queryByText('vLLM outcomes')).not.toBeInTheDocument();
    expect(screen.queryByText('parse error: bad PromQL')).not.toBeInTheDocument();
  });

  it('brings the panels back when Retry succeeds', async () => {
    const user = userEvent.setup();
    let fail = true;
    server.use(
      http.post('/api/admin/metrics/query_range', () => (
        fail
          ? HttpResponse.json({ error: { message: 'Prometheus is not reachable.' } }, { status: 502 })
          : HttpResponse.json({ status: 'success', data: { resultType: 'matrix', result: [] } })
      )),
    );

    render(<MetricsTab />);
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());

    fail = false;
    await user.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => expect(screen.getByText('vLLM outcomes')).toBeInTheDocument());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps the error in the panel when only some panels fail', async () => {
    server.use(
      http.post('/api/admin/metrics/query_range', async ({ request }) => {
        const body = (await request.json()) as { query: string };
        return body.query.includes('munin_phantom_url_total')
          ? HttpResponse.json({ error: { message: 'parse error: bad PromQL' } }, { status: 400 })
          : HttpResponse.json({ status: 'success', data: { resultType: 'matrix', result: [] } });
      }),
    );

    render(<MetricsTab />);

    await waitFor(() => expect(screen.getByText('parse error: bad PromQL')).toBeInTheDocument());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('vLLM outcomes')).toBeInTheDocument();
  });

  it('switching time range re-issues all queries with the new slot', async () => {
    const user = userEvent.setup();
    const bodies: Array<{ query: string; step: string }> = [];
    server.use(
      http.post('/api/admin/metrics/query_range', async ({ request }) => {
        bodies.push((await request.json()) as { query: string; step: string });
        return HttpResponse.json({
          status: 'success',
          data: { resultType: 'matrix', result: [] },
        });
      }),
    );
    render(<MetricsTab />);

    // Initial render -> 10 calls (one per panel)
    await waitFor(() => expect(bodies.length).toBe(10));

    await user.click(screen.getByRole('button', { name: '24h' }));
    expect(screen.getByRole('button', { name: '24h' })).toHaveAttribute('aria-pressed', 'true');

    // Another 10 calls fire after the range changes, counting per hour.
    await waitFor(() => expect(bodies.length).toBe(20));
    const latest = bodies.slice(10);
    expect(latest.every(b => b.step === '3600s')).toBe(true);
    expect(latest.map(b => b.query)).toContain('sum by (purpose) (increase(munin_vllm_request_total[1h]))');
  });

  it('drops a slow answer for a range that was switched away from', async () => {
    const user = userEvent.setup();
    let releaseSlow: () => void = () => {};
    const slow = new Promise<void>(resolve => { releaseSlow = resolve; });
    const series = (n: string) => ({
      status: 'success',
      data: { resultType: 'matrix', result: [{ metric: { kind: n }, values: [[1700000000, '1']] }] },
    });
    server.use(
      http.post('/api/admin/metrics/query_range', async ({ request }) => {
        const body = (await request.json()) as { query: string; step: string };
        if (!body.query.includes('munin_phantom_url_total')) {
          return HttpResponse.json({ status: 'success', data: { resultType: 'matrix', result: [] } });
        }
        // The 6h answer is held until after the 24h one has landed.
        if (body.step === '900s') {
          await slow;
          return HttpResponse.json(series('stale'));
        }
        return HttpResponse.json(series('fresh'));
      }),
    );

    render(<MetricsTab />);
    await user.click(screen.getByRole('button', { name: '24h' }));
    expect(await screen.findByText('fresh')).toBeInTheDocument();

    releaseSlow();
    await new Promise(r => setTimeout(r, 50));
    expect(screen.queryByText('stale')).not.toBeInTheDocument();
    expect(screen.getByText('fresh')).toBeInTheDocument();
  });

  // The colours are CSS variables, so a theme switch recolours a chart that is
  // already drawn. Their values per theme are checked in chartPalette.test.ts.
  it('draws series, legend and frame in theme colours', async () => {
    server.use(
      http.post('/api/admin/metrics/query_range', () =>
        HttpResponse.json({
          status: 'success',
          data: {
            resultType: 'matrix',
            result: [
              { metric: { purpose: 'chat_turn', outcome: 'ok', direction: 'in', terminal_reason: 'done', name: 'search', kind: 'paper' }, values: [[1700000000, '1'], [1700000015, '2']] },
              { metric: { purpose: 'title', outcome: 'retry', direction: 'out', terminal_reason: 'cancelled', name: 'fetch', kind: 'artifact' }, values: [[1700000000, '3'], [1700000015, '4']] },
            ],
          },
        })
      ),
    );

    const { container } = render(<MetricsTab />);

    await waitFor(() => expect(container.querySelectorAll('.recharts-line-curve').length).toBeGreaterThan(0));
    const curves = [...container.querySelectorAll('.recharts-line-curve')];
    expect(curves[0]).toHaveAttribute('stroke', 'var(--chart-1)');
    expect(curves[1]).toHaveAttribute('stroke', 'var(--chart-2)');

    const legend = screen.getAllByText('chat_turn')[0];
    expect(legend.style.color).toBe('var(--chart-1)');

    // jsdom never runs the bars' grow-in, so the bar chart is checked by its legend:
    // the icon is drawn in the bar's own fill.
    const barChart = container.querySelector('.recharts-bar')?.closest('.recharts-wrapper') as HTMLElement;
    const barLegend = within(barChart).getByText('chat_turn');
    expect(barLegend.style.color).toBe('var(--chart-1)');
    expect(barLegend.closest('.recharts-legend-item')?.querySelector('.recharts-legend-icon')).toHaveAttribute('fill', 'var(--chart-1)');

    // No fixed dark hex is left in the drawn SVG.
    expect(container.innerHTML).not.toMatch(/#(30363d|8b949e|1a1f26|e6edf3|58a6ff)/i);
    expect(container.querySelector('.recharts-cartesian-grid line')).toHaveAttribute('stroke', 'var(--color-border)');
  });
});
