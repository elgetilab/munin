import { act, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_CLUSTER_LOAD } from '../../test/jobsHandlers';
import { formatGb, meterTone, nodeUnavailable } from '../../lib/jobsFormat';
import { CLUSTER_POLL_MS, ClusterLoadCard, STALE_AFTER_FAILURES } from './ClusterLoad';

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('ClusterLoadCard', () => {
  afterEach(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  });

  it('shows each node with its CPU, memory and GPU meters, the compute node first', async () => {
    render(<ClusterLoadCard />);
    const card = await screen.findByRole('region', { name: 'Cluster load' });
    expect(within(card).getByText(/3 running, 1 waiting on the cluster/)).toBeInTheDocument();
    expect(within(card).getByText(/updated \d\d:\d\d/)).toBeInTheDocument();

    const items = within(card).getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText('sleipnir')).toBeInTheDocument();
    expect(within(items[0]).getByText('Compute jobs run here')).toBeInTheDocument();
    expect(within(items[1]).getByText('hugin')).toBeInTheDocument();
    expect(within(items[1]).queryByText('Compute jobs run here')).not.toBeInTheDocument();

    const cpu = screen.getByRole('meter', { name: 'CPUs on sleipnir' });
    expect(cpu).toHaveAttribute('aria-valuenow', '25');
    expect(cpu).toHaveAttribute('aria-valuemin', '0');
    expect(cpu).toHaveAttribute('aria-valuemax', '100');
    expect(within(items[0]).getByText('4 / 16 cores')).toBeInTheDocument();
    expect(within(items[0]).getByText('16 / 122.1 GB')).toBeInTheDocument();
    expect(within(items[0]).getByText('12 / 63.7 GB')).toBeInTheDocument();
    expect(within(items[0]).getByText('1 of 2 GPUs in use')).toBeInTheDocument();
    expect(screen.getByRole('meter', { name: 'GPU memory on sleipnir' })).toHaveAttribute('aria-valuenow', '19');

    // GPU memory unknown: the count without a meter.
    expect(screen.queryByRole('meter', { name: 'GPU memory on hugin' })).not.toBeInTheDocument();
    expect(within(items[1]).getByText('2 of 2 in use')).toBeInTheDocument();
    expect(screen.getByRole('meter', { name: 'Memory on hugin' })).toHaveAttribute('aria-valuenow', '54');
  });

  it('colours a busy meter as a warning and a full one as an error', () => {
    expect(meterTone(10)).toBe('bg-accent');
    expect(meterTone(75)).toBe('bg-warning');
    expect(meterTone(90)).toBe('bg-error');
    expect(formatGb(0)).toBe('0');
    expect(formatGb(65536)).toBe('64');
    expect(formatGb(125000)).toBe('122.1');
  });

  it('marks a node that takes no jobs, so its empty meters do not read as free', async () => {
    server.use(http.get('/api/jobs/cluster', () => HttpResponse.json({
      ...MOCK_CLUSTER_LOAD,
      nodes: [
        { ...MOCK_CLUSTER_LOAD.nodes[0], state: 'IDLE+DRAIN', cpus_alloc: 0, mem_alloc_mb: 0, gpus_alloc: 0 },
        { ...MOCK_CLUSTER_LOAD.nodes[1], state: 'DOWN*' },
      ],
    })));
    render(<ClusterLoadCard />);
    const card = await screen.findByRole('region', { name: 'Cluster load' });
    const items = within(card).getAllByRole('listitem');
    expect(within(items[0]).getByText('draining, not taking jobs')).toBeInTheDocument();
    expect(within(items[1]).getByText('down')).toBeInTheDocument();
    expect(screen.getByRole('meter', { name: 'CPUs on sleipnir' }).className).toContain('opacity-50');
  });

  it('shows no badge on a node that is plainly up', async () => {
    render(<ClusterLoadCard />);
    await screen.findByRole('region', { name: 'Cluster load' });
    expect(screen.queryByText(/not taking jobs|^down$/)).not.toBeInTheDocument();
    expect(screen.getByRole('meter', { name: 'CPUs on sleipnir' }).className).not.toContain('opacity-50');
  });

  it.each([
    ['IDLE', null], ['MIXED', null], ['ALLOCATED', null], ['mixed', null], ['', null],
    ['IDLE+DRAIN', 'draining, not taking jobs'], ['MIXED+DRAIN', 'draining, not taking jobs'],
    ['DRAINING', 'draining, not taking jobs'], ['drained', 'draining, not taking jobs'],
    ['DOWN', 'down'], ['DOWN*', 'down'], ['IDLE*', 'down'], ['DOWN+DRAIN', 'down'],
    ['IDLE+NOT_RESPONDING', 'down'], ['FAIL', 'down'], ['MIXED+FAIL', 'down'],
    ['IDLE+MAINT', 'maintenance, not taking jobs'],
  ])('reads the node state %s', (state, label) => {
    expect(nodeUnavailable(state)?.label ?? null).toBe(label);
  });

  it('keeps the last snapshot through a failed read, and drops it only after several in a row', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      let fail = false;
      server.use(http.get('/api/jobs/cluster', () => {
        calls += 1;
        return fail ? HttpResponse.json({}, { status: 503 }) : HttpResponse.json(MOCK_CLUSTER_LOAD);
      }));
      render(<ClusterLoadCard />);
      expect(await screen.findByRole('region', { name: 'Cluster load' })).toBeInTheDocument();

      fail = true;
      for (let i = 1; i < STALE_AFTER_FAILURES; i++) {
        await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS + 50); });
        await vi.waitFor(() => expect(calls).toBe(1 + i));
        await act(async () => { await vi.advanceTimersByTimeAsync(20); });
        expect(screen.getByRole('region', { name: 'Cluster load' })).toBeInTheDocument();
      }

      // A good read in between resets the count.
      fail = false;
      await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS + 50); });
      fail = true;
      for (let i = 1; i < STALE_AFTER_FAILURES; i++) {
        await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS + 50); });
      }
      await act(async () => { await vi.advanceTimersByTimeAsync(20); });
      expect(screen.getByRole('region', { name: 'Cluster load' })).toBeInTheDocument();

      await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS + 50); });
      await vi.waitFor(() => expect(screen.queryByRole('region', { name: 'Cluster load' })).not.toBeInTheDocument());
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('leaves out the GPU column on a node without GPUs', async () => {
    server.use(http.get('/api/jobs/cluster', () => HttpResponse.json({
      ...MOCK_CLUSTER_LOAD,
      nodes: [{ ...MOCK_CLUSTER_LOAD.nodes[0], gpus_alloc: 0, gpus_total: 0, gpus: [] }],
    })));
    render(<ClusterLoadCard />);
    await screen.findByRole('meter', { name: 'CPUs on sleipnir' });
    expect(screen.queryByText(/GPU/)).not.toBeInTheDocument();
  });

  it.each([
    ['a 404 (an older backend)', () => HttpResponse.json({ detail: 'Not Found' }, { status: 404 })],
    ['a 503 (the broker down)', () => HttpResponse.json({ error: { code: 'jobs_unavailable', message: 'down' } }, { status: 503 })],
    ['a network error', () => HttpResponse.error()],
    ['a 200 that is not a snapshot', () => HttpResponse.json({})],
  ])('shows nothing after %s', async (_label, resolver) => {
    let calls = 0;
    server.use(http.get('/api/jobs/cluster', () => { calls += 1; return resolver(); }));
    const { container } = render(<ClusterLoadCard />);
    await vi.waitFor(() => expect(calls).toBeGreaterThan(0));
    await act(async () => { await new Promise(r => setTimeout(r, 20)); });
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('reads again every 30 s while visible, rests while hidden, and reads at once on return', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      let fail = true;
      server.use(http.get('/api/jobs/cluster', () => {
        calls += 1;
        return fail ? HttpResponse.json({}, { status: 503 }) : HttpResponse.json(MOCK_CLUSTER_LOAD);
      }));
      render(<ClusterLoadCard />);
      await vi.waitFor(() => expect(calls).toBe(1));
      expect(screen.queryByRole('region', { name: 'Cluster load' })).not.toBeInTheDocument();

      // It keeps trying after a failure, and shows up once it answers.
      fail = false;
      await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS + 50); });
      expect(calls).toBe(2);
      expect(await screen.findByRole('region', { name: 'Cluster load' })).toBeInTheDocument();

      await act(async () => { setVisibility('hidden'); });
      await act(async () => { await vi.advanceTimersByTimeAsync(CLUSTER_POLL_MS * 3); });
      expect(calls).toBe(2);

      await act(async () => { setVisibility('visible'); });
      await vi.waitFor(() => expect(calls).toBe(3));
    } finally {
      vi.useRealTimers();
    }
  });
});
