import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_ADMIN_JOBS } from '../../test/jobsHandlers';
import { JobsTab } from './JobsTab';

describe('JobsTab', () => {
  it('shows capacity, the pool and the node', async () => {
    render(<JobsTab />);
    expect(await screen.findByText('2 / 8')).toBeInTheDocument();
    expect(screen.getByText('CPUs in use')).toBeInTheDocument();
    expect(screen.getByText('8 / 48 GB')).toBeInTheDocument();
    expect(screen.getByText('29 / 32')).toBeInTheDocument();
    expect(screen.getByText('sleipnir (mixed)')).toBeInTheDocument();
    expect(screen.getByText('4 / 16 CPUs, load 3.2')).toBeInTheDocument();
    expect(screen.getByText(/fake \(test mode\)/)).toBeInTheDocument();
  });

  it('releases a quarantined job account', async () => {
    let released = '';
    server.use(http.post('/api/admin/jobs/pool/:user/release', ({ params }) => {
      released = String(params.user);
      return HttpResponse.json({ user: released, state: 'free' });
    }));
    const user = userEvent.setup();
    render(<JobsTab />);
    await user.click(await screen.findByRole('button', { name: 'Check and release' }));
    expect(await screen.findByText('munin-job-009 is free again.')).toBeInTheDocument();
    expect(released).toBe('munin-job-009');
  });

  it('closes jobs with a notice', async () => {
    let body: unknown = null;
    server.use(http.put('/api/admin/jobs/settings', async ({ request }) => {
      body = await request.json();
      return HttpResponse.json(body);
    }));
    const user = userEvent.setup();
    render(<JobsTab />);
    const accept = await screen.findByRole('checkbox', { name: 'Accept new compute jobs' });
    expect(accept).toBeChecked();
    await user.click(accept);
    await user.type(screen.getByLabelText(/Notice on the Compute page/), 'Closed until Tuesday.');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(body).toEqual({ accepting: false, notice: 'Closed until Tuesday.' }));
  });

  it('lists every user\'s jobs and cancels one after asking', async () => {
    let cancelled = '';
    server.use(http.post('/api/admin/jobs/:id/cancel', ({ params }) => {
      cancelled = String(params.id);
      const job = MOCK_ADMIN_JOBS.find(j => j.id === params.id)!;
      return HttpResponse.json({ ...job, cancel_requested: true });
    }));
    const user = userEvent.setup();
    render(<JobsTab />);
    const table = await screen.findByRole('table', { name: 'Compute jobs' });
    const row = await within(table).findByRole('row', { name: /running fit/ });
    expect(within(row).getAllByText('person@example.org').length).toBeGreaterThan(0);
    expect(within(row).getByText('2 CPU, 8 GB, 1 h')).toBeInTheDocument();
    await user.click(within(row).getByRole('button', { name: 'Cancel running fit' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toHaveTextContent(/They get an email that an admin cancelled it/);
    await user.click(within(dialog).getByRole('button', { name: 'Cancel job' }));
    await waitFor(() => expect(cancelled).toBe('j00000000000c'));
    expect(await within(row).findByText('cancelling')).toBeInTheDocument();
  });

  it('filters the jobs by state and user', async () => {
    const asked: string[] = [];
    server.use(http.get('/api/admin/jobs', ({ request }) => {
      const q = new URL(request.url).searchParams;
      asked.push(`${q.get('state')}|${q.get('user') ?? ''}`);
      return HttpResponse.json({ jobs: [], next_before: null });
    }));
    const user = userEvent.setup();
    render(<JobsTab />);
    await screen.findByText('No jobs match.');
    await user.selectOptions(screen.getByLabelText('State'), 'failed');
    await user.type(screen.getByLabelText('User key'), 'u12');
    await user.click(screen.getByRole('button', { name: 'Filter' }));
    await waitFor(() => expect(asked).toContain('failed|u12'));
    expect(asked[0]).toBe('active|');
  });

  it('edits a user\'s limits and pause, refusing values above the ceiling', async () => {
    let body: Record<string, unknown> | null = null;
    server.use(http.put('/api/admin/jobs/users/:key', async ({ request }) => {
      body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({
        user_key: 'u12', user_email: 'person@example.org', paused: true,
        overrides: { max_active: null, max_gpu_jobs: null, max_cpus: 4, max_mem_gb: null, max_time_min: null },
        effective: { max_active: 2, max_gpu_jobs: 1, max_cpus: 4, max_mem_gb: 32, max_time_min: 240, max_input_bytes: 1, max_output_bytes: 1, max_files: 1000, max_drafts: 3, retention_days: 3, max_retained_bytes: 32212254720 },
        active: 1, jobs_30d: 7, note: null, updated_by: 'admin@example.org', updated_at: '2026-12-21T09:00:00Z',
      });
    }));
    const user = userEvent.setup();
    render(<JobsTab />);
    const users = await screen.findByRole('list', { name: 'Users with job settings' });
    expect(within(users).getByText('Paused')).toBeInTheDocument();
    await user.click(within(users).getByRole('button', { name: 'Edit limits of person@example.org' }));
    const mem = screen.getByLabelText('Memory per job (GB)');
    expect(mem).toHaveValue(16);
    const cpus = screen.getByLabelText('CPUs per job');
    await user.type(cpus, '9');
    expect(screen.getByText('1 to 8, or empty for the default.')).toBeInTheDocument();
    const save = within(users).getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    await user.clear(cpus);
    await user.type(cpus, '4');
    await user.clear(mem);
    await user.click(screen.getByRole('checkbox', { name: /Pause this user's jobs/ }));
    await user.click(save);
    await waitFor(() => expect(body).not.toBeNull());
    expect(body).toEqual({
      paused: true,
      overrides: { max_active: null, max_gpu_jobs: null, max_cpus: 4, max_mem_gb: null, max_time_min: null },
      note: null,
    });
    expect(await within(users).findAllByText('Paused')).toHaveLength(2);
  });

  it('opens a user who is not listed yet by key', async () => {
    const user = userEvent.setup();
    render(<JobsTab />);
    await screen.findByRole('list', { name: 'Users with job settings' });
    await user.type(screen.getByLabelText('Another user'), 'u99');
    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByLabelText('CPUs per job')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Edit limits of person@example.org/, expanded: true })).toBeInTheDocument();
  });
});
