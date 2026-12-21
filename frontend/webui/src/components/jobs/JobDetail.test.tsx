import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_JOB_OPTIONS, MOCK_JOBS, mockJob } from '../../test/jobsHandlers';
import type { Job } from '../../lib/jobsTypes';
import { JobDetail } from './JobDetail';
import { LOG_POLL_MS } from './JobLog';

const byName = (name: string) => MOCK_JOBS.find(j => j.name === name) as Job;

function setup(id: string) {
  const onNavigate = vi.fn();
  const onChanged = vi.fn();
  const user = userEvent.setup();
  render(<JobDetail jobId={id} options={MOCK_JOB_OPTIONS} onNavigate={onNavigate} onChanged={onChanged} />);
  return { user, onNavigate, onChanged };
}

describe('JobDetail', () => {
  it('shows a queued job with its place in the queue and why it waits', async () => {
    setup(byName('queued sweep').id);
    expect(await screen.findByRole('heading', { name: 'queued sweep' })).toBeInTheDocument();
    expect(screen.getByText('Number 1 in the queue of Munin jobs.')).toBeInTheDocument();
    expect(screen.getByText(/People's own jobs go first/)).toBeInTheDocument();
    expect(screen.getByText('You get an email when it ends.')).toBeInTheDocument();
    expect(screen.getByText('2 CPUs, 8 GB memory, 1 h')).toBeInTheDocument();
  });

  it('cancels a running job after asking', async () => {
    let cancelled = false;
    server.use(http.post('/api/jobs/:id/cancel', () => {
      cancelled = true;
      return HttpResponse.json({ ...byName('running fit'), cancel_requested: true });
    }));
    const { user, onChanged } = setup(byName('running fit').id);
    await user.click(await screen.findByRole('button', { name: 'Cancel job' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toHaveTextContent(/kept for 3 days/);
    await user.click(within(dialog).getByRole('button', { name: 'Cancel job' }));
    await waitFor(() => expect(cancelled).toBe(true));
    expect(await screen.findByRole('button', { name: 'Cancelling...' })).toBeDisabled();
    expect(screen.getByText(/Cancel sent/)).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
  });

  it('shows the live log of a running job and reads on from where it stopped', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const froms: (string | null)[] = [];
      server.use(http.get('/api/jobs/:id/log', ({ request }) => {
        const from = new URL(request.url).searchParams.get('from');
        froms.push(from);
        return HttpResponse.json(from === null
          ? { from: 0, next: 12, size: 12, text: '[fake] t=1s\n', eof: false }
          : { from: Number(from), next: 24, size: 24, text: '[fake] t=2s\n', eof: false });
      }));
      setup(byName('running fit').id);
      const log = await screen.findByRole('log', { name: 'Job log' });
      await waitFor(() => expect(log).toHaveTextContent('[fake] t=1s'));
      await act(async () => { await vi.advanceTimersByTimeAsync(LOG_POLL_MS + 50); });
      await waitFor(() => expect(log).toHaveTextContent('[fake] t=1s [fake] t=2s'));
      expect(froms.slice(0, 2)).toEqual([null, '12']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows a finished job with usage, files, previews and the zip', async () => {
    const { user } = setup(byName('finished fit').id);
    expect(await screen.findByText('Finished in 12 min 34 s.')).toBeInTheDocument();
    expect(screen.getByText(/12 min 34 s run, 21 min 40 s CPU time, 2 GB peak memory/)).toBeInTheDocument();
    expect(screen.getByText(/Files are kept until/)).toBeInTheDocument();
    const results = await screen.findByRole('list', { name: 'Results' });
    expect(within(results).getByText('table.csv')).toBeInTheDocument();
    expect(within(results).getByRole('link', { name: 'Download table.csv' }))
      .toHaveAttribute('href', `/api/jobs/${byName('finished fit').id}/files/work/table.csv`);
    expect(screen.getByRole('link', { name: 'Download results (zip)' }))
      .toHaveAttribute('href', `/api/jobs/${byName('finished fit').id}/zip?area=results`);
    await user.click(within(results).getByRole('button', { name: 'Show table.csv' }));
    const table = await screen.findByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'x' })).toBeInTheDocument();
    expect(within(table).getByRole('cell', { name: '2' })).toBeInTheDocument();
    await user.click(within(results).getByRole('button', { name: 'Show result.txt' }));
    expect(await screen.findByText(/ok j000000000001/)).toBeInTheDocument();
  });

  it('runs a finished job again as an editable copy', async () => {
    const { user, onNavigate } = setup(byName('finished fit').id);
    await user.click(await screen.findByRole('button', { name: 'Run again with changes' }));
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith('j0000000000r1'));
  });

  it('says why a job failed', async () => {
    setup(byName('broken fit').id);
    expect(await screen.findByText('The program ended with exit code 1.')).toBeInTheDocument();
  });

  it('deletes the files of an ended job', async () => {
    const { user } = setup(byName('finished fit').id);
    await user.click(await screen.findByRole('button', { name: 'Delete files' }));
    await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete files' }));
    expect(await screen.findByText(/files of this job have been deleted/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run again with changes' })).toBeDisabled();
  });

  it('opens a draft in the form', async () => {
    setup(byName('draft analysis').id);
    expect(await screen.findByRole('heading', { name: 'Draft job' })).toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toHaveValue('draft analysis');
  });

  it('says a job was not found, without Retry', async () => {
    const { user, onNavigate } = setup('j0000000000ff');
    expect(await screen.findByRole('alert')).toHaveTextContent(/not found/);
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'All jobs' }));
    expect(onNavigate).toHaveBeenCalledWith(null);
  });

  it('tells the page when a watched job ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let state: Job['state'] = 'running';
      server.use(http.get('/api/jobs/:id', () => HttpResponse.json(mockJob({
        id: 'j000000000055', name: 'watched', state, started_at: '2026-12-21T10:00:00Z',
        ended_at: state === 'done' ? '2026-12-21T10:01:00Z' : null,
      }))));
      const { onChanged } = setup('j000000000055');
      await screen.findByText('Running');
      state = 'done';
      await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
      expect(await screen.findByText('Done')).toBeInTheDocument();
      expect(onChanged).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});
