/**
 * Munin jobs: the /api/jobs/* and /api/admin/jobs* calls
 * (docs/MUNIN-JOBS-INTERFACES.md section 7.3).
 *
 * Every call goes through apiFetch, so an ended session is noticed. Errors
 * throw JobsApiError with the HTTP status, the error code and the extra fields
 * of the body. The broker's errors arrive bare ({"error": {...}}), the ones
 * retrieval raises itself under "detail" ({"detail": {"error": {...}}}); both
 * are read. Uploads use XMLHttpRequest, one request per chunk, for progress.
 */

import { apiFetch, errorMessage } from './api';
import { appUrl } from './base';
import { HAS } from './installation';
import { classifyApiFailure, noteRefusal, reportApiFailure, xhrAnswer } from './session';
import { UPLOAD_CHUNK_BYTES } from './jobsTypes';
import type {
  AdminJob, AdminJobList, AdminJobsStatus, ClusterLoad, CreateJobRequest, DeleteFileResult, Job, JobFileList,
  JobList, JobListFilter, JobOptions, JobsErrorCode, JobsErrorDetail, JobsSettings, JobState, JobUserList,
  LogChunk, PoolReleaseResult, UpdateJobRequest, UpdateUserJobSettings, UploadResult, UserJobSettings, ZipArea,
} from './jobsTypes';

const JOBS = appUrl('/api/jobs');
const ADMIN = appUrl('/api/admin/jobs');

export class JobsApiError extends Error {
  status: number;
  code: JobsErrorCode;
  field?: string;
  limit?: number;
  used?: number;
  size?: number;
  state?: JobState;

  constructor(status: number, detail: Partial<JobsErrorDetail> & { message: string }) {
    super(detail.message);
    this.name = 'JobsApiError';
    this.status = status;
    this.code = detail.code ?? fallbackCode(status);
    this.field = detail.field;
    this.limit = detail.limit;
    this.used = detail.used;
    this.size = detail.size;
    this.state = detail.state;
  }
}

function fallbackCode(status: number): JobsErrorCode {
  if (status === 401) return 'unauthorized';
  if (status === 404) return 'job_not_found';
  if (status === 503 || status === 502 || status === 504) return 'jobs_unavailable';
  return 'internal_error';
}

function fallbackMessage(status: number): string {
  if (status === 0) return 'The job service could not be reached. Check your connection and try again.';
  if (status === 401) return HAS.ownAccounts ? 'Your session has ended. Sign in again.' : 'Your session has ended.';
  if (status === 404) return 'This job was not found.';
  if (status === 502 || status === 503 || status === 504) return 'The job service is not reachable right now.';
  return `The request failed (${status}).`;
}

/** The error object of a jobs error body, bare or under `detail`. */
export function jobsErrorDetail(body: unknown): Partial<JobsErrorDetail> | null {
  if (!body || typeof body !== 'object') return null;
  const b = body as Record<string, unknown>;
  const pick = (v: unknown) => (v && typeof v === 'object' ? (v as Partial<JobsErrorDetail>) : null);
  const bare = pick(b.error);
  if (bare) return bare;
  const detail = pick(b.detail);
  return detail ? pick((detail as Record<string, unknown>).error) : null;
}

/** Builds the error for a failed response from its status and parsed body (or null). */
export function jobsError(status: number, body: unknown): JobsApiError {
  const detail = jobsErrorDetail(body) ?? {};
  const message = errorMessage(body) || fallbackMessage(status);
  return new JobsApiError(status, { ...detail, message });
}

async function failure(res: Response): Promise<JobsApiError> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* not JSON */
  }
  return jobsError(res.status, body);
}

async function jobsJSON<T>(url: string, init: RequestInit = {}): Promise<T> {
  const res = await apiFetch(url, {
    credentials: 'include',
    ...init,
    headers: {
      ...(init.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(init.headers || {}),
    },
  });
  if (!res.ok) throw await failure(res);
  if (res.status === 204) return null as T;
  return res.json() as Promise<T>;
}

function query(params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

/** A wire path ("in/data/a.csv") with each segment encoded and the slashes kept. */
export function encodeJobPath(path: string): string {
  return path.split('/').map(encodeURIComponent).join('/');
}

const jobUrl = (id: string) => `${JOBS}/${encodeURIComponent(id)}`;

// ── User ─────────────────────────────────────────────────────────────────────

export function fetchJobOptions(): Promise<JobOptions> {
  return jobsJSON<JobOptions>(`${JOBS}/options`);
}

/** How busy the cluster is: per node allocation and GPU memory, job counts. */
export function fetchClusterLoad(): Promise<ClusterLoad> {
  return jobsJSON<ClusterLoad>(`${JOBS}/cluster`);
}

export function fetchJobs(params: { state?: JobListFilter; limit?: number; before?: string } = {}): Promise<JobList> {
  return jobsJSON<JobList>(`${JOBS}${query(params)}`);
}

export function fetchJob(id: string): Promise<Job> {
  return jobsJSON<Job>(jobUrl(id));
}

export function createJob(body: CreateJobRequest): Promise<Job> {
  return jobsJSON<Job>(JOBS, { method: 'POST', body: JSON.stringify(body) });
}

export function updateJob(id: string, patch: UpdateJobRequest): Promise<Job> {
  return jobsJSON<Job>(jobUrl(id), { method: 'PATCH', body: JSON.stringify(patch) });
}

/** null for a removed draft (204); the expired job for an ended one. */
export function deleteJob(id: string): Promise<Job | null> {
  return jobsJSON<Job | null>(jobUrl(id), { method: 'DELETE' });
}

export function submitJob(id: string): Promise<Job> {
  return jobsJSON<Job>(`${jobUrl(id)}/submit`, { method: 'POST', body: '{}' });
}

export function cancelJob(id: string): Promise<Job> {
  return jobsJSON<Job>(`${jobUrl(id)}/cancel`, { method: 'POST', body: '{}' });
}

export function rerunJob(id: string): Promise<Job> {
  return jobsJSON<Job>(`${jobUrl(id)}/rerun`, { method: 'POST', body: '{}' });
}

export function fetchJobLog(id: string, from?: number, max?: number): Promise<LogChunk> {
  return jobsJSON<LogChunk>(`${jobUrl(id)}/log${query({ from, max })}`);
}

export function fetchJobFiles(id: string): Promise<JobFileList> {
  return jobsJSON<JobFileList>(`${jobUrl(id)}/files`);
}

export function deleteJobFile(id: string, path: string): Promise<DeleteFileResult> {
  return jobsJSON<DeleteFileResult>(`${jobUrl(id)}/files/${encodeJobPath(path)}`, { method: 'DELETE' });
}

export function jobFileUrl(id: string, path: string, inline = false): string {
  return `${jobUrl(id)}/files/${encodeJobPath(path)}${inline ? '?inline=1' : ''}`;
}

export function jobZipUrl(id: string, area: ZipArea = 'results'): string {
  return `${jobUrl(id)}/zip?area=${area}`;
}

// ── Uploads ──────────────────────────────────────────────────────────────────

export interface UploadOptions {
  /** Bytes of this file the server has, including the chunk in flight. */
  onProgress?: (sentBytes: number) => void;
  signal?: AbortSignal;
  /** Resume here (the bytes the server already holds). */
  startOffset?: number;
  chunkBytes?: number;
}

function abortError(): DOMException {
  return new DOMException('The upload was stopped.', 'AbortError');
}

function putChunk(url: string, body: Blob, onLoaded: (loaded: number) => void, signal?: AbortSignal): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    signal?.addEventListener('abort', onAbort);
    const done = () => signal?.removeEventListener('abort', onAbort);
    xhr.open('PUT', url);
    xhr.withCredentials = true;
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onLoaded(e.loaded); };
    xhr.onload = () => {
      done();
      let parsed: unknown = null;
      try {
        parsed = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        /* not JSON */
      }
      reportApiFailure(classifyApiFailure(xhrAnswer(xhr)));
      if (xhr.status === 403) noteRefusal(parsed);
      if (xhr.status >= 200 && xhr.status < 300) resolve(parsed as UploadResult);
      else reject(jobsError(xhr.status, parsed));
    };
    xhr.onerror = () => {
      done();
      reportApiFailure('network');
      reject(jobsError(0, null));
    };
    xhr.onabort = () => {
      done();
      reject(abortError());
    };
    xhr.send(body);
  });
}

/**
 * Uploads `file` to `path` (a full wire path, "in/data.csv") in chunks of
 * `chunkBytes` (32 MiB), offset = bytes the server holds. A 409
 * offset_mismatch resumes where the server says the file stands, once per
 * chunk, so a chunk that arrived although its answer was lost is not sent twice.
 */
export async function uploadJobFile(id: string, path: string, file: Blob, opts: UploadOptions = {}): Promise<UploadResult> {
  const chunk = Math.max(1, opts.chunkBytes ?? UPLOAD_CHUNK_BYTES);
  const url = `${jobUrl(id)}/files/${encodeJobPath(path)}`;
  let offset = Math.min(Math.max(0, opts.startOffset ?? 0), file.size);
  let resumed = false;
  for (;;) {
    const start = offset;
    const end = Math.min(file.size, start + chunk);
    let result: UploadResult;
    try {
      result = await putChunk(`${url}?offset=${start}`, file.slice(start, end), (loaded) => {
        opts.onProgress?.(start + Math.min(loaded, end - start));
      }, opts.signal);
    } catch (e) {
      // Resume where the server stands; an empty chunk there (when it already
      // has the whole file) only reads back the totals.
      if (e instanceof JobsApiError && e.code === 'offset_mismatch' && typeof e.size === 'number'
          && !resumed && e.size <= file.size) {
        resumed = true;
        offset = e.size;
        opts.onProgress?.(offset);
        continue;
      }
      throw e;
    }
    resumed = false;
    offset = end;
    opts.onProgress?.(offset);
    if (offset >= file.size) return result;
  }
}

// ── Admin ────────────────────────────────────────────────────────────────────

export function fetchAdminJobs(params: { state?: string; user?: string; limit?: number; before?: string } = {}): Promise<AdminJobList> {
  return jobsJSON<AdminJobList>(`${ADMIN}${query(params)}`);
}

export function fetchAdminJobsStatus(): Promise<AdminJobsStatus> {
  return jobsJSON<AdminJobsStatus>(`${ADMIN}/status`);
}

export function adminCancelJob(id: string): Promise<AdminJob> {
  return jobsJSON<AdminJob>(`${ADMIN}/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: '{}' });
}

export function fetchJobsSettings(): Promise<JobsSettings> {
  return jobsJSON<JobsSettings>(`${ADMIN}/settings`);
}

export function updateJobsSettings(patch: Partial<JobsSettings>): Promise<JobsSettings> {
  return jobsJSON<JobsSettings>(`${ADMIN}/settings`, { method: 'PUT', body: JSON.stringify(patch) });
}

export function fetchJobUsers(): Promise<JobUserList> {
  return jobsJSON<JobUserList>(`${ADMIN}/users`);
}

export function fetchJobUser(userKey: string): Promise<UserJobSettings> {
  return jobsJSON<UserJobSettings>(`${ADMIN}/users/${encodeURIComponent(userKey)}`);
}

export function updateJobUser(userKey: string, patch: UpdateUserJobSettings): Promise<UserJobSettings> {
  return jobsJSON<UserJobSettings>(`${ADMIN}/users/${encodeURIComponent(userKey)}`, { method: 'PUT', body: JSON.stringify(patch) });
}

export function releasePoolUser(poolUser: string): Promise<PoolReleaseResult> {
  return jobsJSON<PoolReleaseResult>(`${ADMIN}/pool/${encodeURIComponent(poolUser)}/release`, { method: 'POST', body: '{}' });
}
