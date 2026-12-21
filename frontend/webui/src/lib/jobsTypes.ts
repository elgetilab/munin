/**
 * Munin jobs: the /api/jobs/* and /api/admin/jobs* shapes. Kept exactly in step
 * with docs/MUNIN-JOBS-INTERFACES.md section 4 and the broker's
 * backend/jobs/munin_jobs/models.py.
 *
 * Timestamps are ISO 8601 UTC strings ("2026-12-21T10:15:00Z"), sizes bytes,
 * memory GiB, time limits minutes.
 */

export type JobState =
  | 'draft' | 'queued' | 'running'
  | 'done' | 'failed' | 'cancelled' | 'timeout' | 'oom'
  | 'expired';

export const ACTIVE_STATES: readonly JobState[] = ['queued', 'running'];
export const ENDED_STATES: readonly JobState[] = ['done', 'failed', 'cancelled', 'timeout', 'oom'];

export type JobReason =
  | 'exit_nonzero' | 'submit_error' | 'node_fail' | 'output_too_large' | 'lost' | 'cancelled_externally'
  | 'user' | 'admin' | 'time_limit' | 'memory_limit' | 'retention' | 'deleted';

export type WaitReason = 'capacity' | 'pool' | 'slurm' | 'maintenance' | 'paused';
export type JobOrigin = 'page' | 'chat';
export type JobListFilter = 'all' | 'active' | 'ended' | 'draft';
export type ZipArea = 'results' | 'inputs' | 'all';
export type PoolState = 'free' | 'leased' | 'quarantined';

export type JobsErrorCode =
  | 'invalid_request' | 'invalid_path' | 'unknown_image' | 'invalid_entry' | 'entry_missing'
  | 'resources_exceed_limit' | 'image_no_gpu' | 'unauthorized' | 'jobs_disabled' | 'jobs_browser_only'
  | 'jobs_paused' | 'job_not_found' | 'file_not_found' | 'wrong_state' | 'limit_active' | 'limit_gpu'
  | 'limit_drafts' | 'offset_mismatch' | 'files_expired' | 'input_too_large' | 'too_many_files'
  | 'jobs_closed' | 'jobs_unavailable' | 'internal_error' | 'limit_storage' | 'upload_busy';

export const ENTRY_EXTENSIONS: readonly string[] = ['.py', '.sh', '.ipynb'];
export const UPLOAD_CHUNK_BYTES = 32 * 1024 * 1024;

// ── Shared pieces ────────────────────────────────────────────────────────────

export interface Resources {
  cpus: number;
  mem_gb: number;
  gpus: number; // 0 or 1
  time_min: number;
}

export interface Usage {
  elapsed_s: number;
  cpu_seconds: number;
  max_rss_mb: number | null;
}

export interface ImageInfo {
  id: string;
  label: string;
  description: string;
  packages: string[];
  gpu: boolean;
}

export interface JobLimits {
  max_active: number;
  max_gpu_jobs: number;
  max_cpus: number;
  max_mem_gb: number;
  max_time_min: number;
  max_input_bytes: number;
  max_output_bytes: number;
  max_files: number;
  max_drafts: number;
  retention_days: number;
  /** What a user's jobs may keep on disk together, checked at submit. */
  max_retained_bytes: number;
}

export interface Capacity {
  cpus_total: number;
  cpus_used: number;
  mem_gb_total: number;
  mem_gb_used: number;
  gpus_total: number;
  gpus_used: number;
  queued: number;
  running: number;
}

// ── Cluster load (GET /api/jobs/cluster) ────────────────────────────────────
//
// Aggregates only: what SLURM has allocated per node and what each GPU holds.
// Memory is MB (1 GB = 1024 MB). Memory is allocated, not used.

export interface ClusterGpu {
  index: number;
  name: string;
  mem_used_mb: number;
  mem_total_mb: number;
  /** null when nvidia-smi prints [N/A]. */
  util_pct: number | null;
}

export interface ClusterNode {
  name: string;
  /** The node Compute jobs run on. */
  compute: boolean;
  state: string;
  cpus_alloc: number;
  cpus_total: number;
  cpu_load: number | null;
  mem_alloc_mb: number;
  mem_total_mb: number;
  gpus_alloc: number;
  gpus_total: number;
  /** Per-GPU memory, null when it could not be read. */
  gpus: ClusterGpu[] | null;
}

export interface ClusterLoad {
  nodes: ClusterNode[];
  jobs_running: number;
  jobs_pending: number;
  updated_at: string;
}

// ── Jobs ─────────────────────────────────────────────────────────────────────

export interface Job {
  id: string;
  name: string;
  image: string;
  entry: string | null;
  args: string[];
  resources: Resources;
  notify: boolean;
  origin: JobOrigin;
  conversation_id: string | null;
  rerun_of: string | null;
  state: JobState;
  reason: JobReason | null;
  wait_reason: WaitReason | null;
  queue_position: number | null;
  cancel_requested: boolean;
  exit_code: number | null;
  input_bytes: number;
  output_bytes: number | null;
  usage: Usage | null;
  created_at: string;
  submitted_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  expires_at: string | null;
}

export interface AdminJob extends Job {
  user_key: string;
  user_email: string;
  pool_user: string | null;
  slurm_job_id: string | null;
  cancelled_by_admin: string | null;
}

export interface JobList {
  jobs: Job[];
  next_before: string | null;
}

export interface AdminJobList {
  jobs: AdminJob[];
  next_before: string | null;
}

export interface CreateJobRequest {
  name: string;
  image?: string;
  entry?: string | null;
  args?: string[];
  resources?: Partial<Resources>;
  notify?: boolean;
}

export type UpdateJobRequest = Partial<Omit<CreateJobRequest, 'resources'>> & {
  resources?: Partial<Resources>;
};

export interface JobUsageCounts {
  active: number;
  gpu_active: number;
  drafts: number;
}

export interface JobOptions {
  images: ImageInfo[];
  limits: JobLimits;
  defaults: Resources;
  entry_extensions: string[];
  usage: JobUsageCounts;
  capacity: Capacity;
  paused: boolean;
  accepting: boolean;
  notice: string | null;
  next_drain: string | null;
}

// ── Files and log ────────────────────────────────────────────────────────────

export interface UploadResult {
  path: string;
  size: number;
  input_bytes: number;
}

export interface DeleteFileResult {
  path: string;
  input_bytes: number;
}

export interface JobFile {
  path: string; // "in/...", "work/...", "out/log.txt"
  size: number;
  mtime: string | null;
}

export interface JobFileList {
  files: JobFile[];
  input_bytes: number;
  output_bytes: number | null;
  truncated: boolean;
  complete: boolean;
}

export interface LogChunk {
  from: number;
  next: number;
  size: number;
  text: string;
  eof: boolean;
}

// ── Admin ────────────────────────────────────────────────────────────────────

export interface QuarantinedUid {
  user: string;
  uid: number;
  job_id: string | null;
  since: string;
  note: string | null;
}

export interface PoolStatus {
  size: number;
  free: number;
  leased: number;
  quarantined: QuarantinedUid[];
}

export interface NodeStatus {
  name: string;
  state: string;
  cpu_load: number | null;
  cpus_alloc: number;
  cpus_total: number;
}

export interface AdminJobsStatus {
  backend: 'fake' | 'slurm';
  accepting: boolean;
  notice: string | null;
  capacity: Capacity;
  pool: PoolStatus;
  node: NodeStatus | null;
  next_drain: string | null;
}

export interface JobsSettings {
  accepting: boolean;
  notice: string | null;
}

/** null = no override (the default applies). */
export interface LimitOverrides {
  max_active: number | null;
  max_gpu_jobs: number | null;
  max_cpus: number | null;
  max_mem_gb: number | null;
  max_time_min: number | null;
}

export interface UserJobSettings {
  user_key: string;
  user_email: string | null;
  paused: boolean;
  overrides: LimitOverrides;
  effective: JobLimits;
  active: number;
  jobs_30d: number;
  note: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

/** Any subset. In `overrides`, null clears an override, a missing key keeps it. */
export interface UpdateUserJobSettings {
  paused?: boolean;
  overrides?: Partial<LimitOverrides>;
  note?: string | null;
}

export interface JobUserList {
  defaults: JobLimits;
  users: UserJobSettings[];
}

export interface PoolReleaseResult {
  user: string;
  state: PoolState;
}

// ── Errors ───────────────────────────────────────────────────────────────────

/** The `error` object of a jobs error body (bare, or under `detail`). */
export interface JobsErrorDetail {
  code: JobsErrorCode;
  message: string;
  field?: string;
  limit?: number;
  used?: number;
  size?: number;
  state?: JobState;
}
