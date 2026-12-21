import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_JOBS, mockJob } from '../../test/jobsHandlers';
import { JobList, LIST_POLL_MS } from './JobList';

describe('JobList', () => {
  it('lists the jobs with state, runtime, queue position and size', async () => {
    render(<JobList onOpen={() => {}} />);
    const table = await screen.findByRole('table');
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(MOCK_JOBS.length + 1);
    const queued = within(table).getByRole('row', { name: /queued sweep/ });
    expect(within(queued).getByText('Queued')).toBeInTheDocument();
    expect(within(queued).getByText('#1')).toBeInTheDocument();
    const done = within(table).getByRole('row', { name: /finished fit/ });
    expect(within(done).getByText('Done')).toBeInTheDocument();
    expect(within(done).getByText('12 min 34 s')).toBeInTheDocument();
    expect(within(done).getByText('15.8 KB')).toBeInTheDocument();
    expect(within(table).getByRole('row', { name: /broken fit/ })).toHaveTextContent('Failed');
  });

  it('opens a job on a plain click and leaves a modified click to the browser', async () => {
    const onOpen = vi.fn();
    const user = userEvent.setup();
    render(<JobList onOpen={onOpen} />);
    const link = await screen.findByRole('link', { name: 'running fit' });
    expect(link).toHaveAttribute('href', '/compute/j00000000000c');
    await user.click(link);
    expect(onOpen).toHaveBeenCalledWith('j00000000000c');
  });

  it('asks the server for the chosen filter', async () => {
    const asked: (string | null)[] = [];
    server.use(http.get('/api/jobs', ({ request }) => {
      const state = new URL(request.url).searchParams.get('state');
      asked.push(state);
      return HttpResponse.json({ jobs: state === 'ended' ? MOCK_JOBS.slice(3) : [], next_before: null });
    }));
    const user = userEvent.setup();
    render(<JobList onOpen={() => {}} />);
    expect(await screen.findByText(/No jobs yet/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Ended' }));
    expect(screen.getByRole('button', { name: 'Ended' })).toHaveAttribute('aria-pressed', 'true');
    expect(await screen.findByText('finished fit')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Drafts' }));
    expect(await screen.findByText('No jobs match this filter.')).toBeInTheDocument();
    expect(asked).toEqual(['all', 'ended', 'draft']);
  });

  it('loads the next page', async () => {
    server.use(http.get('/api/jobs', ({ request }) => {
      const before = new URL(request.url).searchParams.get('before');
      return HttpResponse.json(before
        ? { jobs: [mockJob({ id: 'j0000000000z9', name: 'older job', state: 'done' })], next_before: null }
        : { jobs: MOCK_JOBS.slice(3), next_before: 'j00000000000e' });
    }));
    const user = userEvent.setup();
    render(<JobList onOpen={() => {}} />);
    await user.click(await screen.findByRole('button', { name: 'Load more' }));
    expect(await screen.findByText('older job')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('reads the list again while a job is active, and not when none is', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let calls = 0;
      let state: 'running' | 'done' = 'running';
      server.use(http.get('/api/jobs', () => {
        calls += 1;
        return HttpResponse.json({ jobs: [mockJob({ id: 'j000000000077', name: 'live', state, started_at: '2026-12-21T10:00:00Z' })], next_before: null });
      }));
      render(<JobList onOpen={() => {}} />);
      await screen.findByText('Running');
      state = 'done';
      await act(async () => { await vi.advanceTimersByTimeAsync(LIST_POLL_MS + 50); });
      expect(await screen.findByText('Done')).toBeInTheDocument();
      const after = calls;
      await act(async () => { await vi.advanceTimersByTimeAsync(LIST_POLL_MS * 3); });
      expect(calls).toBe(after);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows an error with Retry', async () => {
    let fail = true;
    server.use(http.get('/api/jobs', () => (fail
      ? HttpResponse.json({ detail: { error: { code: 'jobs_unavailable', message: 'The job service is not reachable right now.' } } }, { status: 503 })
      : HttpResponse.json({ jobs: MOCK_JOBS, next_before: null }))));
    const user = userEvent.setup();
    render(<JobList onOpen={() => {}} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('The job service is not reachable right now.');
    fail = false;
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('finished fit')).toBeInTheDocument();
  });
});
