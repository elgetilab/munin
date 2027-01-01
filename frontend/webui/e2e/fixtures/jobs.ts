import type { Page, Route } from '@playwright/test';
import { appPathOf } from './test';

// A stateful fake broker for the Jobs page, behind page.route. It keeps jobs,
// their uploaded bytes, logs and results, answers every /api/jobs and
// /api/admin/jobs route of docs/MUNIN-JOBS-INTERFACES.md section 4, and moves
// jobs along only when the test calls advance() (draft -> queued at submit,
// then queued -> running -> done, one step per call). Install it after
// installMocks: Playwright asks the newest route first.

export interface FakeJob {
  id: string;
  name: string;
  image: string;
  entry: string | null;
  args: string[];
  resources: { cpus: number; mem_gb: number; gpus: number; time_min: number };
  notify: boolean;
  origin: 'page';
  conversation_id: null;
  rerun_of: string | null;
  state: string;
  reason: string | null;
  wait_reason: string | null;
  queue_position: number | null;
  cancel_requested: boolean;
  exit_code: number | null;
  input_bytes: number;
  output_bytes: number | null;
  usage: { elapsed_s: number; cpu_seconds: number; max_rss_mb: number | null } | null;
  created_at: string;
  submitted_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  expires_at: string | null;
  user_key: string;
  user_email: string;
  pool_user: string | null;
  slurm_job_id: string | null;
  cancelled_by_admin: string | null;
}

export interface FakeBroker {
  jobs: FakeJob[];
  files: Record<string, Record<string, Buffer>>;
  logs: Record<string, string>;
  accepting: boolean;
  notice: string | null;
  /** What GET /api/jobs/cluster answers; null answers 404, as an older backend does. */
  cluster: Record<string, unknown> | null;
  /** Moves every queued job to running and every running job to done. */
  advance: () => void;
  /** A job in a given state with its files, for pages that start there. */
  seed: (overrides: Partial<FakeJob>, files?: Record<string, string>) => FakeJob;
}

const LIMITS = {
  max_active: 2, max_gpu_jobs: 1, max_cpus: 8, max_mem_gb: 32, max_time_min: 240,
  max_input_bytes: 2147483648, max_output_bytes: 10737418240, max_files: 1000, max_drafts: 3, retention_days: 3, max_retained_bytes: 32212254720,
};

const IMAGES = [
  {
    id: 'sci-python', label: 'Scientific Python', description: 'Python 3.12 with the usual scientific stack.',
    packages: ['python 3.12', 'numpy', 'scipy', 'pandas', 'scikit-learn', 'matplotlib', 'h5py', 'numba', 'papermill'], gpu: false,
  },
  {
    id: 'pytorch-cuda', label: 'PyTorch with CUDA', description: 'PyTorch on CUDA for GPU work.',
    packages: ['python 3.12', 'pytorch', 'torchvision', 'numpy', 'pandas', 'papermill'], gpu: true,
  },
];

// Fixed times, so screenshots and text do not depend on the clock.
const T0 = Date.parse('2026-12-21T10:00:00Z');
const iso = (offsetS: number) => new Date(T0 + offsetS * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
// The cluster load: sleipnir with a warning-level memory meter, hugin with an
// error-level CPU meter and its GPU memory unknown.
export const CLUSTER = {
  nodes: [
    {
      name: 'sleipnir', compute: true, state: 'MIXED', cpus_alloc: 6, cpus_total: 16, cpu_load: 4.1,
      mem_alloc_mb: 98304, mem_total_mb: 125000, gpus_alloc: 1, gpus_total: 2,
      gpus: [
        { index: 0, name: 'NVIDIA GeForce RTX 5090', mem_used_mb: 31000, mem_total_mb: 32607, util_pct: 97 },
        { index: 1, name: 'NVIDIA GeForce RTX 5090', mem_used_mb: 512, mem_total_mb: 32607, util_pct: 0 },
      ],
    },
    {
      name: 'hugin', compute: false, state: 'MIXED', cpus_alloc: 18, cpus_total: 20, cpu_load: 0.35,
      mem_alloc_mb: 65536, mem_total_mb: 122000, gpus_alloc: 2, gpus_total: 2, gpus: null,
    },
  ],
  jobs_running: 3,
  jobs_pending: 1,
  updated_at: '2026-12-21T10:00:00Z',
};

// sleipnir drained (as during the Monday maintenance): nothing allocated, and
// the card must not read that as free.
export const CLUSTER_DRAINED = {
  ...CLUSTER,
  nodes: [
    { ...CLUSTER.nodes[0], state: 'IDLE+DRAIN', cpus_alloc: 0, mem_alloc_mb: 0, gpus_alloc: 0 },
    CLUSTER.nodes[1],
  ],
  jobs_running: 1,
  jobs_pending: 2,
};

// A drain far ahead, so no warning shows unless a test wants one.
const NEXT_DRAIN = '2099-01-05T03:00:00Z';

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}
function error(route: Route, status: number, code: string, message: string, extra: Record<string, unknown> = {}) {
  return json(route, { error: { code, message, ...extra } }, status);
}

export async function installJobsMocks(page: Page): Promise<FakeBroker> {
  let counter = 0;
  const newId = () => `j${(0xa00000000000 + ++counter).toString(16)}`;
  const broker: FakeBroker = {
    jobs: [],
    files: {},
    logs: {},
    accepting: true,
    notice: null,
    cluster: CLUSTER,
    advance: () => {
      for (const job of broker.jobs) {
        if (job.state === 'running') {
          job.state = 'done';
          job.exit_code = 0;
          job.ended_at = iso(130);
          job.expires_at = iso(130 + 3 * 86400);
          job.usage = { elapsed_s: 70, cpu_seconds: 70, max_rss_mb: 2048 };
          broker.logs[job.id] += '[fake] t=70s\ndone\n';
          broker.files[job.id]['work/result.txt'] = Buffer.from(`ok ${job.id}\n`);
          broker.files[job.id]['work/table.csv'] = Buffer.from('x,y\n1,2\n');
          job.output_bytes = Object.entries(broker.files[job.id])
            .filter(([p]) => !p.startsWith('in/')).reduce((s, [, b]) => s + b.length, 0) + broker.logs[job.id].length;
          job.pool_user = null;
        } else if (job.state === 'queued') {
          job.state = 'running';
          job.wait_reason = null;
          job.queue_position = null;
          job.started_at = iso(60);
          broker.logs[job.id] = '[fake] t=1s\n[fake] t=2s\n';
        }
      }
    },
    seed: (overrides, files = {}) => {
      const job = makeJob({ id: newId(), ...overrides });
      broker.jobs.unshift(job);
      broker.files[job.id] = Object.fromEntries(Object.entries(files).map(([p, s]) => [p, Buffer.from(s)]));
      broker.logs[job.id] = job.state === 'draft' ? '' : files['out/log.txt'] ?? '[fake] t=1s\n';
      job.input_bytes = Object.entries(broker.files[job.id]).filter(([p]) => p.startsWith('in/')).reduce((s, [, b]) => s + b.length, 0);
      return job;
    },
  };

  function makeJob(overrides: Partial<FakeJob>): FakeJob {
    return {
      id: newId(), name: 'job', image: 'sci-python', entry: null, args: [],
      resources: { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60 }, notify: true, origin: 'page',
      conversation_id: null, rerun_of: null, state: 'draft', reason: null, wait_reason: null, queue_position: null,
      cancel_requested: false, exit_code: null, input_bytes: 0, output_bytes: null, usage: null,
      created_at: iso(0), submitted_at: null, started_at: null, ended_at: null, expires_at: iso(86400),
      user_key: 'u12', user_email: 'person@example.org', pool_user: null, slurm_job_id: null, cancelled_by_admin: null,
      ...overrides,
    };
  }

  const active = () => broker.jobs.filter(j => j.state === 'queued' || j.state === 'running');
  const options = () => {
    const used = active();
    return {
      images: IMAGES, limits: LIMITS, defaults: { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60 },
      entry_extensions: ['.py', '.sh', '.ipynb'],
      usage: { active: used.length, gpu_active: used.filter(j => j.resources.gpus).length, drafts: broker.jobs.filter(j => j.state === 'draft').length },
      capacity: capacity(), paused: false, accepting: broker.accepting, notice: broker.notice, next_drain: NEXT_DRAIN,
    };
  };
  const capacity = () => {
    const used = active();
    return {
      cpus_total: 8, cpus_used: used.reduce((s, j) => s + j.resources.cpus, 0),
      mem_gb_total: 48, mem_gb_used: used.reduce((s, j) => s + j.resources.mem_gb, 0),
      gpus_total: 1, gpus_used: used.reduce((s, j) => s + j.resources.gpus, 0),
      queued: used.filter(j => j.state === 'queued').length, running: used.filter(j => j.state === 'running').length,
    };
  };
  // What a user sees: the admin fields left out.
  const publicJob = (j: FakeJob) => {
    const { user_key: _k, user_email: _e, pool_user: _p, slurm_job_id: _s, cancelled_by_admin: _c, ...rest } = j;
    return rest;
  };
  const ended = (s: string) => ['done', 'failed', 'cancelled', 'timeout', 'oom'].includes(s);
  const listFilter = (state: string | null) => (j: FakeJob) => {
    if (!state || state === 'all') return true;
    if (state === 'active') return j.state === 'queued' || j.state === 'running';
    if (state === 'ended') return ended(j.state) || j.state === 'expired';
    return j.state === state;
  };

  await page.route(/\/api\/(admin\/)?jobs(\/|\?|$)/, async (route) => {
    const req = route.request();
    const m = req.method();
    const url = new URL(req.url());
    const p = appPathOf(req.url());
    const q = url.searchParams;

    // ── admin ──
    if (p === '/api/admin/jobs') {
      const jobs = broker.jobs.filter(listFilter(q.get('state'))).filter(j => !q.get('user') || j.user_key === q.get('user'));
      return json(route, { jobs, next_before: null });
    }
    if (p === '/api/admin/jobs/status') {
      return json(route, {
        backend: 'fake', accepting: broker.accepting, notice: broker.notice, capacity: capacity(),
        pool: { size: 32, free: 32 - active().length, leased: active().length,
          quarantined: [{ user: 'munin-job-009', uid: 61009, job_id: null, since: iso(0), note: 'process left' }] },
        node: { name: 'sleipnir', state: active().length ? 'MIXED' : 'IDLE', cpu_load: 1.5, cpus_alloc: capacity().cpus_used, cpus_total: 16 },
        next_drain: NEXT_DRAIN,
      });
    }
    if (p === '/api/admin/jobs/settings') {
      if (m === 'PUT') {
        const body = req.postDataJSON() as { accepting?: boolean; notice?: string | null };
        if (body.accepting !== undefined) broker.accepting = body.accepting;
        if (body.notice !== undefined) broker.notice = body.notice;
      }
      return json(route, { accepting: broker.accepting, notice: broker.notice });
    }
    if (p === '/api/admin/jobs/users') {
      return json(route, { defaults: LIMITS, users: [{
        user_key: 'u12', user_email: 'person@example.org', paused: false,
        overrides: { max_active: null, max_gpu_jobs: null, max_cpus: null, max_mem_gb: 16, max_time_min: null },
        effective: { ...LIMITS, max_mem_gb: 16 }, active: active().length, jobs_30d: broker.jobs.length, note: 'asked for less',
        updated_by: 'admin@example.org', updated_at: iso(0),
      }] });
    }
    const adminCancel = p.match(/^\/api\/admin\/jobs\/([^/]+)\/cancel$/);
    if (adminCancel) {
      const job = broker.jobs.find(j => j.id === adminCancel[1]);
      if (!job) return error(route, 404, 'job_not_found', 'This job was not found.');
      job.cancel_requested = true;
      job.cancelled_by_admin = 'admin@example.org';
      return json(route, job);
    }
    if (p.startsWith('/api/admin/jobs')) return json(route, {});

    // ── user ──
    if (p === '/api/jobs/options') return json(route, options());
    if (p === '/api/jobs/cluster') {
      return broker.cluster ? json(route, broker.cluster) : json(route, { detail: 'Not Found' }, 404);
    }
    if (p === '/api/jobs' && m === 'GET') {
      return json(route, { jobs: broker.jobs.filter(listFilter(q.get('state'))).map(publicJob), next_before: null });
    }
    if (p === '/api/jobs' && m === 'POST') {
      const body = req.postDataJSON() as Partial<FakeJob> & { resources?: Partial<FakeJob['resources']> };
      const job = makeJob({ ...body, resources: { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60, ...(body.resources ?? {}) } });
      broker.jobs.unshift(job);
      broker.files[job.id] = {};
      broker.logs[job.id] = '';
      return json(route, publicJob(job), 201);
    }
    const match = p.match(/^\/api\/jobs\/([^/]+)(?:\/(.*))?$/);
    if (!match) return error(route, 404, 'job_not_found', 'This job was not found.');
    const [, id, rest = ''] = match;
    const job = broker.jobs.find(j => j.id === id);
    if (!job) return error(route, 404, 'job_not_found', 'This job was not found.');
    const files = broker.files[id];

    if (rest === '' && m === 'GET') return json(route, publicJob(job));
    if (rest === '' && m === 'PATCH') {
      const body = req.postDataJSON() as Partial<FakeJob> & { resources?: Partial<FakeJob['resources']> };
      Object.assign(job, body, { resources: { ...job.resources, ...(body.resources ?? {}) } });
      return json(route, publicJob(job));
    }
    if (rest === '' && m === 'DELETE') {
      if (job.state === 'draft') {
        broker.jobs = broker.jobs.filter(j => j !== job);
        return route.fulfill({ status: 204 });
      }
      broker.files[id] = {};
      Object.assign(job, { state: 'expired', reason: 'deleted' });
      return json(route, publicJob(job));
    }
    if (rest.startsWith('files/in/') && m === 'PUT') {
      const path = decodeURIComponent(rest.slice('files/'.length));
      const offset = Number(q.get('offset') ?? 0);
      const chunk = req.postDataBuffer() ?? Buffer.alloc(0);
      const before = offset > 0 ? files[path] ?? Buffer.alloc(0) : Buffer.alloc(0);
      if (offset > 0 && before.length !== offset) return error(route, 409, 'offset_mismatch', 'Resume at the file size.', { size: before.length });
      files[path] = Buffer.concat([before, chunk]);
      job.input_bytes = Object.entries(files).filter(([k]) => k.startsWith('in/')).reduce((s, [, b]) => s + b.length, 0);
      return json(route, { path, size: files[path].length, input_bytes: job.input_bytes });
    }
    if (rest.startsWith('files/in/') && m === 'DELETE') {
      delete files[decodeURIComponent(rest.slice('files/'.length))];
      return json(route, { path: rest.slice(6), input_bytes: job.input_bytes });
    }
    if (rest === 'files') {
      const all: Record<string, Buffer> = { ...files };
      if (job.state !== 'draft') all['out/log.txt'] = Buffer.from(broker.logs[id] ?? '');
      const list = Object.entries(all)
        .filter(([k]) => job.state === 'draft' || job.state === 'queued' || job.state === 'running' ? k.startsWith('in/') : true)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([path, b]) => ({ path, size: b.length, mtime: iso(120) }));
      return json(route, { files: list, input_bytes: job.input_bytes, output_bytes: job.output_bytes, truncated: false, complete: ended(job.state) || job.state === 'draft' });
    }
    if (rest.startsWith('files/') && m === 'GET') {
      const path = decodeURIComponent(rest.slice('files/'.length));
      const body = path === 'out/log.txt' ? Buffer.from(broker.logs[id] ?? '') : files[path];
      if (!body) return error(route, 404, 'file_not_found', 'No such file.');
      const type = path.endsWith('.csv') ? 'text/csv' : path.endsWith('.png') ? 'image/png' : 'text/plain';
      return route.fulfill({ status: 200, contentType: type, body });
    }
    if (rest === 'zip') return route.fulfill({ status: 200, contentType: 'application/zip', body: Buffer.from('PK\u0005\u0006') });
    if (rest === 'submit') {
      if (job.state !== 'draft') return error(route, 409, 'wrong_state', 'Only a draft can be submitted.', { state: job.state });
      if (!job.entry || !files[`in/${job.entry}`]) return error(route, 400, 'entry_missing', 'Upload the file to run first.');
      if (active().length >= LIMITS.max_active) {
        return error(route, 409, 'limit_active', `You already have ${LIMITS.max_active} jobs queued or running. Wait for one to end or cancel one.`, { limit: LIMITS.max_active });
      }
      Object.assign(job, {
        state: 'queued', wait_reason: 'slurm', queue_position: broker.jobs.filter(j => j.state === 'queued').length + 1,
        submitted_at: iso(30), expires_at: null, pool_user: 'munin-job-001', slurm_job_id: 'f1001',
      });
      return json(route, publicJob(job));
    }
    if (rest === 'cancel') {
      job.cancel_requested = true;
      return json(route, publicJob(job));
    }
    if (rest === 'rerun') {
      const copy = makeJob({ ...job, id: newId(), state: 'draft', rerun_of: job.id, reason: null, exit_code: null,
        submitted_at: null, started_at: null, ended_at: null, usage: null, output_bytes: null, pool_user: null, slurm_job_id: null });
      broker.jobs.unshift(copy);
      broker.files[copy.id] = Object.fromEntries(Object.entries(files).filter(([k]) => k.startsWith('in/')));
      broker.logs[copy.id] = '';
      return json(route, publicJob(copy), 201);
    }
    if (rest === 'log') {
      const text = broker.logs[id] ?? '';
      const size = Buffer.byteLength(text);
      const from = q.has('from') ? Math.min(Number(q.get('from')), size) : 0;
      return json(route, { from, next: size, size, text: Buffer.from(text).subarray(from).toString(), eof: ended(job.state) });
    }
    return error(route, 404, 'job_not_found', 'This job was not found.');
  });

  return broker;
}
