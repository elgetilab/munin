import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_JOB_OPTIONS, mockJob } from '../../test/jobsHandlers';
import type { JobOptions } from '../../lib/jobsTypes';
import { NewJobForm } from './NewJobForm';

function setup(opts: Partial<JobOptions> = {}, props: Partial<Parameters<typeof NewJobForm>[0]> = {}) {
  const onSubmitted = vi.fn();
  const onClose = vi.fn();
  const user = userEvent.setup();
  render(<NewJobForm options={{ ...MOCK_JOB_OPTIONS, ...opts }} onSubmitted={onSubmitted} onClose={onClose} {...props} />);
  return { user, onSubmitted, onClose };
}

const script = () => new File(['print(1)\n'], 'fit.py', { type: 'text/x-python' });

// Records what the form sent, in order.
function recordCalls() {
  const calls: { method: string; path: string; body: unknown }[] = [];
  server.use(
    http.post('/api/jobs', async ({ request }) => {
      const body = await request.json();
      calls.push({ method: 'POST', path: '/api/jobs', body });
      return HttpResponse.json(mockJob({ id: 'j0000000000a1', state: 'draft', entry: null }), { status: 201 });
    }),
    http.put('/api/jobs/:id/files/*', ({ request }) => {
      calls.push({ method: 'PUT', path: new URL(request.url).pathname, body: null });
      return HttpResponse.json({ path: 'in/fit.py', size: 9, input_bytes: 9 });
    }),
    http.patch('/api/jobs/:id', async ({ request }) => {
      const body = await request.json();
      calls.push({ method: 'PATCH', path: new URL(request.url).pathname, body });
      return HttpResponse.json(mockJob({ id: 'j0000000000a1', state: 'draft' }));
    }),
    http.post('/api/jobs/:id/submit', ({ request }) => {
      calls.push({ method: 'POST', path: new URL(request.url).pathname, body: null });
      return HttpResponse.json(mockJob({ id: 'j0000000000a1', state: 'queued', queue_position: 1 }));
    }),
  );
  return calls;
}

describe('NewJobForm', () => {
  it('shows the note on what a job can and cannot do, and the images with their contents', () => {
    setup();
    expect(screen.getByText(/It has no network/)).toBeInTheDocument();
    expect(screen.getByText(/kept 3 days after the job ends/)).toBeInTheDocument();
    expect(screen.getByText('Do not upload personal or confidential data.')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Scientific Python/ })).toBeChecked();
    expect(screen.getByText(/Contains: python 3.12, numpy, scipy/)).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Email me when it ends' })).toBeChecked();
  });

  it('shows the user limits and marks a value above them', async () => {
    const { user } = setup({ limits: { ...MOCK_JOB_OPTIONS.limits, max_mem_gb: 16 } });
    expect(screen.getByText('1 to 16 GB')).toBeInTheDocument();
    const mem = screen.getByLabelText('Memory (GB)');
    await user.clear(mem);
    await user.type(mem, '20');
    expect(mem).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('Choose 1 to 16 GB of memory.')).toBeInTheDocument();
    const cpus = screen.getByLabelText('CPUs');
    await user.clear(cpus);
    await user.type(cpus, '9');
    expect(screen.getByText('Choose 1 to 8 CPUs.')).toBeInTheDocument();
    const time = screen.getByLabelText('Time limit (minutes)');
    await user.clear(time);
    expect(screen.getAllByText('Enter a number.').length).toBeGreaterThan(0);
  });

  it('offers a GPU only on an image that has one', async () => {
    const { user } = setup();
    const gpu = screen.getByRole('checkbox', { name: 'Use a GPU' });
    expect(gpu).toBeDisabled();
    await user.click(screen.getByRole('radio', { name: /PyTorch with CUDA/ }));
    expect(gpu).toBeEnabled();
    await user.click(gpu);
    expect(gpu).toBeChecked();
    await user.click(screen.getByRole('radio', { name: /Scientific Python/ }));
    expect(gpu).not.toBeChecked();
    expect(gpu).toBeDisabled();
  });

  it('refuses to submit without a name or a file to run', async () => {
    const calls = recordCalls();
    const { user, onSubmitted } = setup();
    await user.click(screen.getByRole('button', { name: 'Submit job' }));
    expect(screen.getByText('Give the job a name.')).toBeInTheDocument();
    expect(screen.getByText('Choose the file to run.')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Check the fields marked below.');
    expect(calls).toEqual([]);
    expect(onSubmitted).not.toHaveBeenCalled();
  });

  it('uploads a dropped script with progress, picks it to run, and submits the draft', async () => {
    const calls = recordCalls();
    const { user, onSubmitted } = setup();
    await user.type(screen.getByLabelText('Name'), 'fit spectra');
    await user.upload(screen.getByLabelText('Choose input files'), script());
    const files = await screen.findByRole('list', { name: 'Input files' });
    await within(files).findByText('Uploaded');
    expect(screen.getByLabelText('File to run')).toHaveValue('fit.py');
    await user.type(screen.getByLabelText(/Arguments/), '--n 100 "a b"');
    await user.click(screen.getByRole('button', { name: 'Submit job' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalled());
    expect(calls.map(c => `${c.method} ${c.path}`)).toEqual([
      'POST /api/jobs',
      'PUT /api/jobs/j0000000000a1/files/in/fit.py',
      'PATCH /api/jobs/j0000000000a1',
      'POST /api/jobs/j0000000000a1/submit',
    ]);
    expect(calls[2].body).toEqual({
      name: 'fit spectra', image: 'sci-python', entry: 'fit.py', args: ['--n', '100', 'a b'],
      resources: { cpus: 2, mem_gb: 8, time_min: 60, gpus: 0 }, notify: true,
    });
    expect(onSubmitted.mock.calls[0][0].state).toBe('queued');
  });

  it('adds the example script as an upload, picks it to run, and names the job', async () => {
    const calls = recordCalls();
    const { user, onSubmitted } = setup();
    expect(screen.getByText(/damped oscillation/i, { selector: 'pre' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add an example script' }));
    const files = await screen.findByRole('list', { name: 'Input files' });
    await within(files).findByText('Uploaded');
    expect(within(files).getByText('example.py')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add an example script' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('File to run')).toHaveValue('example.py');
    expect(screen.getByLabelText('Name')).toHaveValue('example');
    await user.click(screen.getByRole('button', { name: 'Submit job' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalled());
    expect(calls.map(c => `${c.method} ${c.path}`)).toContain('PUT /api/jobs/j0000000000a1/files/in/example.py');
  });

  it('takes files dropped on the drop zone', async () => {
    recordCalls();
    setup();
    const zone = screen.getByTestId('jobs-dropzone');
    const file = script();
    fireEvent.dragEnter(zone, { dataTransfer: { types: ['Files'], files: [file] } });
    fireEvent.drop(zone, { dataTransfer: { types: ['Files'], files: [file] } });
    expect(await screen.findByText('Uploaded')).toBeInTheDocument();
  });

  it('refuses inputs above the size limit before uploading', async () => {
    const calls = recordCalls();
    const { user } = setup({ limits: { ...MOCK_JOB_OPTIONS.limits, max_input_bytes: 4 } });
    await user.upload(screen.getByLabelText('Choose input files'), script());
    expect(screen.getByRole('alert')).toHaveTextContent(/would take the inputs past 4 B/);
    expect(calls).toEqual([]);
  });

  it('shows a failed upload with Retry', async () => {
    recordCalls();
    server.use(http.put('/api/jobs/:id/files/*', () => HttpResponse.json(
      { error: { code: 'input_too_large', message: 'Inputs are limited to 2 GB.', limit: 1, used: 1 } }, { status: 413 },
    )));
    const { user } = setup();
    await user.upload(screen.getByLabelText('Choose input files'), script());
    expect(await screen.findByText(/Inputs are limited to 2 GB/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('says why it cannot submit at the active-job limit', async () => {
    const calls = recordCalls();
    const { user } = setup({ usage: { active: 2, gpu_active: 0, drafts: 0 } });
    expect(screen.getByText(/You already have 2 jobs queued or running/)).toBeInTheDocument();
    await user.type(screen.getByLabelText('Name'), 'third');
    await user.upload(screen.getByLabelText('Choose input files'), script());
    await screen.findByText('Uploaded');
    await user.click(screen.getByRole('button', { name: 'Submit job' }));
    expect(screen.getByRole('alert')).toHaveTextContent(/You already have 2 jobs queued or running/);
    expect(calls.some(c => c.path.endsWith('/submit'))).toBe(false);
  });

  it('says so when an admin paused the user', () => {
    setup({ paused: true });
    expect(screen.getByText(/An admin has paused your jobs/)).toBeInTheDocument();
  });

  it('shows the broker refusing the submit, on the field it names', async () => {
    recordCalls();
    server.use(http.post('/api/jobs/:id/submit', () => HttpResponse.json(
      { error: { code: 'resources_exceed_limit', message: 'At most 4 CPUs for you.', field: 'resources.cpus', limit: 4 } }, { status: 400 },
    )));
    const { user, onSubmitted } = setup();
    await user.type(screen.getByLabelText('Name'), 'x');
    await user.upload(screen.getByLabelText('Choose input files'), script());
    await screen.findByText('Uploaded');
    await user.click(screen.getByRole('button', { name: 'Submit job' }));
    expect(await screen.findAllByText('At most 4 CPUs for you.')).toHaveLength(2);
    expect(screen.getByLabelText('CPUs')).toHaveAttribute('aria-invalid', 'true');
    expect(onSubmitted).not.toHaveBeenCalled();
  });

  it('warns when the time limit runs into the weekly maintenance', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-28T01:30:00Z'));
    try {
      setup();
      expect(screen.queryByText(/weekly maintenance/)).not.toBeInTheDocument();
      fireEvent.change(screen.getByLabelText('Time limit (minutes)'), { target: { value: '120' } });
      expect(screen.getByText(/weekly maintenance/)).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('edits an existing draft with its files, and can discard it', async () => {
    let deleted = false;
    server.use(
      http.get('/api/jobs/:id/files', () => HttpResponse.json({
        files: [{ path: 'in/run.sh', size: 12, mtime: null }, { path: 'in/data.csv', size: 30, mtime: null }],
        input_bytes: 42, output_bytes: null, truncated: false, complete: true,
      })),
      http.delete('/api/jobs/:id', () => { deleted = true; return new HttpResponse(null, { status: 204 }); }),
    );
    const draft = mockJob({ id: 'j0000000000r1', name: 'copy', entry: 'run.sh', args: ['x y'], rerun_of: 'j00000000000d' });
    const { user, onClose } = setup({}, { draft });
    expect(screen.getByRole('heading', { name: 'Run again with changes' })).toBeInTheDocument();
    expect(screen.getByLabelText('Name')).toHaveValue('copy');
    expect(screen.getByLabelText(/Arguments/)).toHaveValue('"x y"');
    expect(await screen.findByText('data.csv')).toBeInTheDocument();
    expect(screen.getByLabelText('File to run')).toHaveValue('run.sh');
    await user.click(screen.getByRole('button', { name: 'Discard draft' }));
    await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Discard draft' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledWith(true));
    expect(deleted).toBe(true);
  });
});
