import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { MOCK_JOB_OPTIONS } from '../test/jobsHandlers';
import {
  createJob, deleteJob, encodeJobPath, fetchJobOptions, fetchJobs, jobFileUrl, jobsError, JobsApiError, jobZipUrl,
  submitJob, updateJobUser, uploadJobFile,
} from './jobsApi';

describe('jobsApi', () => {
  it('reads the options', async () => {
    expect(await fetchJobOptions()).toEqual(MOCK_JOB_OPTIONS);
  });

  it('sends the list filter as a query', async () => {
    let url = '';
    server.use(http.get('/api/jobs', ({ request }) => {
      url = request.url;
      return HttpResponse.json({ jobs: [], next_before: null });
    }));
    await fetchJobs({ state: 'active', limit: 20, before: 'j000000000009' });
    const q = new URL(url).searchParams;
    expect(q.get('state')).toBe('active');
    expect(q.get('limit')).toBe('20');
    expect(q.get('before')).toBe('j000000000009');
  });

  it('reads a bare broker error with its extra fields', async () => {
    server.use(http.post('/api/jobs/:id/submit', () => HttpResponse.json(
      { error: { code: 'limit_active', message: 'You already have 2 jobs queued or running.', limit: 2 } }, { status: 409 },
    )));
    const err = await submitJob('j000000000001').catch(e => e);
    expect(err).toBeInstanceOf(JobsApiError);
    expect(err.status).toBe(409);
    expect(err.code).toBe('limit_active');
    expect(err.limit).toBe(2);
    expect(err.message).toBe('You already have 2 jobs queued or running.');
  });

  it('reads an error retrieval raised itself, under detail', async () => {
    server.use(http.post('/api/jobs', () => HttpResponse.json(
      { detail: { error: { code: 'jobs_unavailable', message: 'The job service is not reachable right now.' } } }, { status: 503 },
    )));
    const err = await createJob({ name: 'x' }).catch(e => e);
    expect(err.code).toBe('jobs_unavailable');
    expect(err.message).toBe('The job service is not reachable right now.');
  });

  it('falls back to the status when the body says nothing', () => {
    const err = jobsError(502, null);
    expect(err.code).toBe('jobs_unavailable');
    expect(err.message).toMatch(/not reachable/);
    expect(jobsError(404, 'not json').code).toBe('job_not_found');
  });

  it('gives null for a removed draft', async () => {
    expect(await deleteJob('j00000000000a')).toBeNull();
    expect((await deleteJob('j00000000000d'))?.state).toBe('expired');
  });

  it('encodes each path segment and keeps the slashes', () => {
    expect(encodeJobPath('in/data dir/a#1.csv')).toBe('in/data%20dir/a%231.csv');
    expect(jobFileUrl('j000000000001', 'work/a b.png', true)).toBe('/api/jobs/j000000000001/files/work/a%20b.png?inline=1');
    expect(jobZipUrl('j000000000001')).toBe('/api/jobs/j000000000001/zip?area=results');
    expect(jobZipUrl('j000000000001', 'inputs')).toBe('/api/jobs/j000000000001/zip?area=inputs');
  });

  it('sends only the admin override keys given', async () => {
    let body: unknown = null;
    server.use(http.put('/api/admin/jobs/users/:key', async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({});
    }));
    await updateJobUser('u12', { overrides: { max_mem_gb: 16, max_cpus: null } });
    expect(body).toEqual({ overrides: { max_mem_gb: 16, max_cpus: null } });
  });
});

describe('uploadJobFile', () => {
  const file = (n: number) => new Blob([new Uint8Array(n).fill(65)]);

  // jsdom's XMLHttpRequest does not hand a Blob body to msw (it arrives as the
  // text "undefined"), so the fake server works out each chunk's end from the
  // offsets alone. The bytes themselves are checked in the browser (e2e/jobs.spec.ts).
  const chunkedServer = (total: number, chunk: number, seen: number[]) =>
    http.put('/api/jobs/:id/files/*', ({ request }) => {
      const offset = Number(new URL(request.url).searchParams.get('offset'));
      seen.push(offset);
      const size = Math.min(total, offset + chunk);
      return HttpResponse.json({ path: 'in/a.bin', size, input_bytes: size });
    });

  it('sends chunks at the offset the server holds, and reports progress', async () => {
    const seen: number[] = [];
    server.use(chunkedServer(25, 10, seen));
    const progress: number[] = [];
    const result = await uploadJobFile('j000000000001', 'in/a.bin', file(25), { chunkBytes: 10, onProgress: n => progress.push(n) });
    expect(seen).toEqual([0, 10, 20]);
    expect(result).toEqual({ path: 'in/a.bin', size: 25, input_bytes: 25 });
    expect(progress).toContain(10);
    expect(progress.at(-1)).toBe(25);
  });

  it('starts at a given offset', async () => {
    const seen: number[] = [];
    server.use(chunkedServer(25, 10, seen));
    await uploadJobFile('j000000000001', 'in/a.bin', file(25), { chunkBytes: 10, startOffset: 20 });
    expect(seen).toEqual([20]);
  });

  it('sends an empty file as one request', async () => {
    const seen: number[] = [];
    server.use(http.put('/api/jobs/:id/files/*', ({ request }) => {
      seen.push(Number(new URL(request.url).searchParams.get('offset')));
      return HttpResponse.json({ path: 'in/empty.txt', size: 0, input_bytes: 0 });
    }));
    await uploadJobFile('j000000000001', 'in/empty.txt', file(0));
    expect(seen).toEqual([0]);
  });

  it('resumes where the server says the file stands', async () => {
    const offsets: number[] = [];
    server.use(http.put('/api/jobs/:id/files/*', async ({ request }) => {
      const offset = Number(new URL(request.url).searchParams.get('offset'));
      offsets.push(offset);
      if (offset === 0) {
        return HttpResponse.json({ error: { code: 'offset_mismatch', message: 'Resume at 10.', size: 10 } }, { status: 409 });
      }
      return HttpResponse.json({ path: 'in/a.bin', size: 15, input_bytes: 15 });
    }));
    const result = await uploadJobFile('j000000000001', 'in/a.bin', file(15), { chunkBytes: 100 });
    expect(offsets).toEqual([0, 10]);
    expect(result.size).toBe(15);
  });

  it('stops with the error when the inputs would be too large', async () => {
    server.use(http.put('/api/jobs/:id/files/*', () => HttpResponse.json(
      { error: { code: 'input_too_large', message: 'Inputs are limited to 2 GB.', limit: 2147483648, used: 2147483000 } }, { status: 413 },
    )));
    const err = await uploadJobFile('j000000000001', 'in/a.bin', file(5)).catch(e => e);
    expect(err.code).toBe('input_too_large');
    expect(err.used).toBe(2147483000);
  });

  it('stops when aborted', async () => {
    const controller = new AbortController();
    controller.abort();
    const err = await uploadJobFile('j000000000001', 'in/a.bin', file(5), { signal: controller.signal }).catch(e => e);
    expect(err.name).toBe('AbortError');
  });
});
