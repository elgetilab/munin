// msw handlers and fixtures for Munin jobs (docs/MUNIN-JOBS-INTERFACES.md 7.4).
// One handler per route in section 4. They answer with fixtures and do not keep
// state; a test that needs a sequence overrides a route with server.use().
// No real names or addresses: person@example.org, u12.

import { http, HttpResponse } from 'msw';
import type {
  AdminJob, AdminJobsStatus, ClusterLoad, Job, JobFileList, JobLimits, JobOptions, JobUserList, UserJobSettings,
} from '../lib/jobsTypes';

const JOBS = '/api/jobs';
const ADMIN = '/api/admin/jobs';

export const MOCK_JOB_LIMITS: JobLimits = {
  max_active: 2, max_gpu_jobs: 1, max_cpus: 8, max_mem_gb: 32, max_time_min: 240,
  max_input_bytes: 2147483648, max_output_bytes: 10737418240, max_files: 1000,
  max_drafts: 3, retention_days: 3, max_retained_bytes: 32212254720,
};

export const MOCK_JOB_OPTIONS: JobOptions = {
  images: [
    {
      id: 'sci-python', label: 'Scientific Python',
      description: 'Python 3.12 with the usual scientific stack.',
      packages: ['python 3.12', 'numpy', 'scipy', 'pandas', 'scikit-learn', 'matplotlib', 'h5py', 'numba', 'papermill'],
      gpu: false,
    },
    {
      id: 'pytorch-cuda', label: 'PyTorch with CUDA',
      description: 'PyTorch on CUDA for GPU work.',
      packages: ['python 3.12', 'pytorch', 'torchvision', 'numpy', 'pandas', 'papermill'],
      gpu: true,
    },
  ],
  limits: MOCK_JOB_LIMITS,
  defaults: { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60 },
  entry_extensions: ['.py', '.sh', '.ipynb'],
  usage: { active: 1, gpu_active: 0, drafts: 1 },
  capacity: { cpus_total: 8, cpus_used: 2, mem_gb_total: 48, mem_gb_used: 8, gpus_total: 1, gpus_used: 0, queued: 1, running: 1 },
  paused: false,
  accepting: true,
  notice: null,
  next_drain: '2026-12-28T03:00:00Z',
};

export function mockJob(overrides: Partial<Job> = {}): Job {
  return {
    id: 'j000000000001',
    name: 'fit spectra',
    image: 'sci-python',
    entry: 'fit.py',
    args: [],
    resources: { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60 },
    notify: true,
    origin: 'page',
    conversation_id: null,
    rerun_of: null,
    state: 'draft',
    reason: null,
    wait_reason: null,
    queue_position: null,
    cancel_requested: false,
    exit_code: null,
    input_bytes: 2048,
    output_bytes: null,
    usage: null,
    created_at: '2026-12-21T10:00:00Z',
    submitted_at: null,
    started_at: null,
    ended_at: null,
    expires_at: null,
    ...overrides,
  };
}

export function mockAdminJob(overrides: Partial<AdminJob> = {}): AdminJob {
  return {
    ...mockJob(),
    user_key: 'u12',
    user_email: 'person@example.org',
    pool_user: null,
    slurm_job_id: null,
    cancelled_by_admin: null,
    ...overrides,
  };
}

export const MOCK_JOBS: Job[] = [
  mockJob({ id: 'j00000000000a', name: 'draft analysis', state: 'draft', entry: null, input_bytes: 0, expires_at: '2026-12-22T10:00:00Z' }),
  mockJob({
    id: 'j00000000000b', name: 'queued sweep', state: 'queued', wait_reason: 'slurm', queue_position: 1,
    submitted_at: '2026-12-21T10:05:00Z',
  }),
  mockJob({
    id: 'j00000000000c', name: 'running fit', state: 'running', submitted_at: '2026-12-21T09:00:00Z',
    started_at: '2026-12-21T09:01:00Z',
  }),
  mockJob({
    id: 'j00000000000d', name: 'finished fit', state: 'done', exit_code: 0, submitted_at: '2026-12-20T09:00:00Z',
    started_at: '2026-12-20T09:01:00Z', ended_at: '2026-12-20T09:13:34Z', output_bytes: 14120,
    usage: { elapsed_s: 754, cpu_seconds: 1300, max_rss_mb: 2048 }, expires_at: '2026-12-23T09:13:34Z',
  }),
  mockJob({
    id: 'j00000000000e', name: 'broken fit', state: 'failed', reason: 'exit_nonzero', exit_code: 1,
    submitted_at: '2026-12-20T08:00:00Z', started_at: '2026-12-20T08:01:00Z', ended_at: '2026-12-20T08:02:00Z',
    output_bytes: 512, usage: { elapsed_s: 60, cpu_seconds: 30, max_rss_mb: null }, expires_at: '2026-12-23T08:02:00Z',
  }),
];

export const MOCK_JOB_FILES: JobFileList = {
  files: [
    { path: 'in/fit.py', size: 2048, mtime: '2026-12-21T10:01:00Z' },
    { path: 'out/log.txt', size: 5120, mtime: '2026-12-21T10:20:00Z' },
    { path: 'work/result.txt', size: 16, mtime: '2026-12-21T10:20:00Z' },
    { path: 'work/table.csv', size: 9, mtime: '2026-12-21T10:20:00Z' },
  ],
  input_bytes: 2048,
  output_bytes: 5145,
  truncated: false,
  complete: true,
};

export const MOCK_ADMIN_JOBS: AdminJob[] = MOCK_JOBS.filter(j => j.state !== 'draft').map((j, i) => mockAdminJob({
  ...j,
  pool_user: j.state === 'running' || j.state === 'queued' ? `munin-job-00${i + 1}` : null,
  slurm_job_id: j.state === 'draft' ? null : `f100${i + 1}`,
}));

export const MOCK_ADMIN_JOBS_STATUS: AdminJobsStatus = {
  backend: 'fake',
  accepting: true,
  notice: null,
  capacity: MOCK_JOB_OPTIONS.capacity,
  pool: {
    size: 32, free: 29, leased: 2,
    quarantined: [{ user: 'munin-job-009', uid: 61009, job_id: 'j00000000000f', since: '2026-12-21T08:00:00Z', note: 'process left' }],
  },
  node: { name: 'sleipnir', state: 'MIXED', cpu_load: 3.2, cpus_alloc: 4, cpus_total: 16 },
  next_drain: '2026-12-28T03:00:00Z',
};

export function mockJobUser(overrides: Partial<UserJobSettings> = {}): UserJobSettings {
  return {
    user_key: 'u12', user_email: 'person@example.org', paused: false,
    overrides: { max_active: null, max_gpu_jobs: null, max_cpus: null, max_mem_gb: 16, max_time_min: null },
    effective: { ...MOCK_JOB_LIMITS, max_mem_gb: 16 },
    active: 1, jobs_30d: 7, note: null,
    updated_by: 'admin@example.org', updated_at: '2026-12-21T09:00:00Z',
    ...overrides,
  };
}

export const MOCK_JOB_USERS: JobUserList = {
  defaults: MOCK_JOB_LIMITS,
  users: [
    mockJobUser(),
    mockJobUser({
      user_key: 'u34', user_email: 'other@example.org', paused: true,
      overrides: { max_active: null, max_gpu_jobs: null, max_cpus: null, max_mem_gb: null, max_time_min: null },
      effective: MOCK_JOB_LIMITS, active: 0, jobs_30d: 2, note: 'asked to pause', updated_by: null, updated_at: null,
    }),
  ],
};

export const MOCK_CLUSTER_LOAD: ClusterLoad = {
  nodes: [
    {
      name: 'sleipnir', compute: true, state: 'MIXED', cpus_alloc: 4, cpus_total: 16, cpu_load: 3.2,
      mem_alloc_mb: 16384, mem_total_mb: 125000, gpus_alloc: 1, gpus_total: 2,
      gpus: [
        { index: 0, name: 'NVIDIA GeForce RTX 5090', mem_used_mb: 12288, mem_total_mb: 32607, util_pct: 40 },
        { index: 1, name: 'NVIDIA GeForce RTX 5090', mem_used_mb: 0, mem_total_mb: 32607, util_pct: 0 },
      ],
    },
    {
      name: 'hugin', compute: false, state: 'MIXED', cpus_alloc: 12, cpus_total: 20, cpu_load: 0.35,
      mem_alloc_mb: 65536, mem_total_mb: 122000, gpus_alloc: 2, gpus_total: 2, gpus: null,
    },
  ],
  jobs_running: 3,
  jobs_pending: 1,
  updated_at: '2026-12-22T01:00:00Z',
};

const findJob = (id: string) => MOCK_JOBS.find(j => j.id === id);
const notFound = () => HttpResponse.json(
  { error: { code: 'job_not_found', message: 'This job was not found.' } }, { status: 404 },
);

export const jobsHandlers = [
  http.get(`${JOBS}/options`, () => HttpResponse.json(MOCK_JOB_OPTIONS)),
  http.get(`${JOBS}/cluster`, () => HttpResponse.json(MOCK_CLUSTER_LOAD)),
  http.get(JOBS, () => HttpResponse.json({ jobs: MOCK_JOBS, next_before: null })),
  http.post(JOBS, async ({ request }) => {
    const body = await request.json() as Record<string, unknown>;
    const resources = { ...MOCK_JOB_OPTIONS.defaults, ...(body.resources as object | undefined) };
    return HttpResponse.json(mockJob({ id: 'j0000000000a1', entry: null, input_bytes: 0, ...body, resources } as Partial<Job>), { status: 201 });
  }),
  http.get(`${JOBS}/:id`, ({ params }) => {
    const job = findJob(String(params.id));
    return job ? HttpResponse.json(job) : notFound();
  }),
  http.patch(`${JOBS}/:id`, async ({ request, params }) => {
    const body = await request.json() as Record<string, unknown>;
    const job = findJob(String(params.id)) ?? mockJob({ id: String(params.id) });
    const resources = { ...job.resources, ...(body.resources as object | undefined) };
    return HttpResponse.json({ ...job, ...body, resources });
  }),
  http.delete(`${JOBS}/:id`, ({ params }) => {
    const job = findJob(String(params.id));
    if (!job || job.state === 'draft') return new HttpResponse(null, { status: 204 });
    return HttpResponse.json({ ...job, state: 'expired', reason: 'deleted' });
  }),
  http.put(`${JOBS}/:id/files/*`, async ({ request, params }) => {
    const body = await request.arrayBuffer();
    const offset = Number(new URL(request.url).searchParams.get('offset') ?? 0);
    const path = String((params as Record<string, string>)['0'] ?? '');
    return HttpResponse.json({ path, size: offset + body.byteLength, input_bytes: offset + body.byteLength });
  }),
  http.delete(`${JOBS}/:id/files/*`, ({ params }) => {
    const path = String((params as Record<string, string>)['0'] ?? '');
    return HttpResponse.json({ path, input_bytes: 0 });
  }),
  http.get(`${JOBS}/:id/files`, () => HttpResponse.json(MOCK_JOB_FILES)),
  http.get(`${JOBS}/:id/files/*`, ({ params }) => {
    const path = String((params as Record<string, string>)['0'] ?? '');
    if (path.endsWith('.csv')) return new HttpResponse('x,y\n1,2\n', { headers: { 'Content-Type': 'text/csv' } });
    return new HttpResponse('ok j000000000001\n', { headers: { 'Content-Type': 'text/plain' } });
  }),
  http.get(`${JOBS}/:id/zip`, () => new HttpResponse('PK', { headers: { 'Content-Type': 'application/zip' } })),
  http.post(`${JOBS}/:id/submit`, ({ params }) => HttpResponse.json(mockJob({
    id: String(params.id), state: 'queued', wait_reason: 'slurm', queue_position: 1, submitted_at: '2026-12-21T10:05:00Z',
  }))),
  http.post(`${JOBS}/:id/cancel`, ({ params }) => {
    const job = findJob(String(params.id)) ?? mockJob({ id: String(params.id), state: 'running' });
    return HttpResponse.json({ ...job, cancel_requested: true });
  }),
  http.post(`${JOBS}/:id/rerun`, ({ params }) => {
    const job = findJob(String(params.id)) ?? mockJob();
    return HttpResponse.json(mockJob({
      ...job, id: 'j0000000000r1', state: 'draft', rerun_of: job.id, reason: null, exit_code: null,
      submitted_at: null, started_at: null, ended_at: null, usage: null, output_bytes: null, expires_at: null,
    }), { status: 201 });
  }),
  http.get(`${JOBS}/:id/log`, () => HttpResponse.json({
    from: 0, next: 24, size: 24, text: '[fake] t=1s\n[fake] t=2s\n', eof: false,
  })),

  http.get(ADMIN, () => HttpResponse.json({ jobs: MOCK_ADMIN_JOBS, next_before: null })),
  http.get(`${ADMIN}/status`, () => HttpResponse.json(MOCK_ADMIN_JOBS_STATUS)),
  http.get(`${ADMIN}/settings`, () => HttpResponse.json({ accepting: true, notice: null })),
  http.put(`${ADMIN}/settings`, async ({ request }) => {
    const body = await request.json() as Record<string, unknown>;
    return HttpResponse.json({ accepting: true, notice: null, ...body });
  }),
  http.get(`${ADMIN}/users`, () => HttpResponse.json(MOCK_JOB_USERS)),
  http.get(`${ADMIN}/users/:key`, ({ params }) => HttpResponse.json(
    MOCK_JOB_USERS.users.find(u => u.user_key === params.key) ?? mockJobUser({ user_key: String(params.key) }),
  )),
  http.put(`${ADMIN}/users/:key`, async ({ request, params }) => {
    const body = await request.json() as Partial<UserJobSettings> & { overrides?: Record<string, number | null> };
    const user = MOCK_JOB_USERS.users.find(u => u.user_key === params.key) ?? mockJobUser({ user_key: String(params.key) });
    return HttpResponse.json({ ...user, ...body, overrides: { ...user.overrides, ...(body.overrides ?? {}) } });
  }),
  http.post(`${ADMIN}/pool/:user/release`, ({ params }) => HttpResponse.json({ user: String(params.user), state: 'free' })),
  http.post(`${ADMIN}/:id/cancel`, ({ params }) => {
    const job = MOCK_ADMIN_JOBS.find(j => j.id === params.id) ?? mockAdminJob({ id: String(params.id), state: 'running' });
    return HttpResponse.json({ ...job, cancel_requested: true });
  }),
];
