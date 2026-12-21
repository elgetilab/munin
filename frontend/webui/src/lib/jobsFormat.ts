/**
 * Munin jobs: words and numbers for the Jobs page and the admin tab. State
 * labels, the sentences for a reason or a wait, runtimes, sizes, and the
 * client-side checks the form runs before the broker does them again.
 */

import { ACTIVE_STATES, ENDED_STATES } from './jobsTypes';
import type { ImageInfo, Job, JobFile, JobLimits, JobReason, JobState, Resources, WaitReason } from './jobsTypes';

export const STATE_LABELS: Record<JobState, string> = {
  draft: 'Draft',
  queued: 'Queued',
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
  cancelled: 'Cancelled',
  timeout: 'Out of time',
  oom: 'Out of memory',
  expired: 'Files deleted',
};

/** Theme classes for a state badge: text and a tinted background. */
export function stateTone(state: JobState): string {
  switch (state) {
    case 'done': return 'bg-success/15 text-success';
    case 'running': return 'bg-accent/15 text-accent';
    case 'queued': return 'bg-warning/15 text-warning';
    case 'failed': case 'timeout': case 'oom': return 'bg-error/10 text-error';
    default: return 'bg-bg-tertiary text-text-secondary';
  }
}

export function isActive(state: JobState): boolean {
  return ACTIVE_STATES.includes(state);
}

export function isEnded(state: JobState): boolean {
  return ENDED_STATES.includes(state);
}

const REASONS: Record<JobReason, string> = {
  exit_nonzero: 'The program ended with an error.',
  submit_error: 'The cluster refused to start the job.',
  node_fail: 'The cluster node had a problem while the job ran.',
  output_too_large: 'The job wrote more than the result limit, so its results were removed. The log is kept.',
  lost: 'The cluster lost track of the job.',
  cancelled_externally: 'The job was stopped on the cluster.',
  user: 'You cancelled the job.',
  admin: 'An admin cancelled the job.',
  time_limit: 'The job reached its time limit.',
  memory_limit: 'The job ran out of memory. Ask for more memory or use less.',
  retention: 'The files were deleted after the retention period.',
  deleted: 'You deleted the files.',
};

/** A sentence for the job's reason, with the exit code where there is one. */
export function reasonText(job: Pick<Job, 'reason' | 'exit_code'>): string | null {
  if (!job.reason) return null;
  const text = REASONS[job.reason] ?? null;
  if (job.reason === 'exit_nonzero' && job.exit_code !== null && job.exit_code !== undefined) {
    return `The program ended with exit code ${job.exit_code}.`;
  }
  return text;
}

const WAITS: Record<WaitReason, string> = {
  capacity: 'Compute jobs together are using all the room they get. It starts when another job ends.',
  pool: 'Waiting for a free job account on the cluster.',
  slurm: 'Waiting for the cluster. People\'s own jobs go first.',
  maintenance: 'Its time limit would run into the weekly maintenance, so it starts after it.',
  paused: 'Compute is closed for now. It starts when it opens again.',
};

export function waitText(reason: WaitReason | null): string | null {
  return reason ? WAITS[reason] ?? null : null;
}

// ── Numbers ──────────────────────────────────────────────────────────────────

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return '-';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v >= 100 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, '')} ${units[i]}`;
}

/** "45 s", "12 min 3 s", "2 h 05 min". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '-';
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) {
    const rest = s % 60;
    return rest ? `${Math.floor(s / 60)} min ${rest} s` : `${s / 60} min`;
  }
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${h} h ${String(m).padStart(2, '0')} min`;
}

/** A time limit in minutes as "45 min", "4 h", "1 h 30 min". */
export function formatMinutes(min: number): string {
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

/** Seconds the job has run: started to ended, or to now while it runs. */
export function runtimeSeconds(job: Pick<Job, 'started_at' | 'ended_at' | 'usage'>, now: number = Date.now()): number | null {
  if (!job.started_at) return job.usage ? job.usage.elapsed_s : null;
  const start = Date.parse(job.started_at);
  const end = job.ended_at ? Date.parse(job.ended_at) : now;
  if (Number.isNaN(start) || Number.isNaN(end)) return null;
  return Math.max(0, Math.round((end - start) / 1000));
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return '-';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '-';
  return d.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

/** True when a job of `timeMin` minutes started now would still run at the drain. */
export function crossesDrain(nextDrain: string | null, timeMin: number, now: number = Date.now()): boolean {
  if (!nextDrain) return false;
  const drain = Date.parse(nextDrain);
  if (Number.isNaN(drain)) return false;
  return now < drain && now + timeMin * 60_000 > drain;
}

/** The drain is due within the next `hours` hours. */
export function drainSoon(nextDrain: string | null, hours = 24, now: number = Date.now()): boolean {
  if (!nextDrain) return false;
  const drain = Date.parse(nextDrain);
  return !Number.isNaN(drain) && drain > now && drain - now <= hours * 3_600_000;
}

// ── Form checks ──────────────────────────────────────────────────────────────

export type ResourceErrors = Partial<Record<keyof Resources, string>>;

/** The same limits the broker checks (2.4), with sentences for the form. */
export function checkResources(r: Resources, limits: JobLimits, image: ImageInfo | undefined): ResourceErrors {
  const errors: ResourceErrors = {};
  const whole = (v: number) => Number.isInteger(v);
  if (!whole(r.cpus) || r.cpus < 1 || r.cpus > limits.max_cpus) {
    errors.cpus = `Choose 1 to ${limits.max_cpus} CPUs.`;
  }
  if (!whole(r.mem_gb) || r.mem_gb < 1 || r.mem_gb > limits.max_mem_gb) {
    errors.mem_gb = `Choose 1 to ${limits.max_mem_gb} GB of memory.`;
  }
  if (!whole(r.time_min) || r.time_min < 1 || r.time_min > limits.max_time_min) {
    errors.time_min = `Choose 1 to ${limits.max_time_min} minutes (${formatMinutes(limits.max_time_min)}).`;
  }
  if (r.gpus !== 0 && r.gpus !== 1) {
    errors.gpus = 'A job can use one GPU at most.';
  } else if (r.gpus === 1 && limits.max_gpu_jobs < 1) {
    errors.gpus = 'Your jobs cannot use a GPU.';
  } else if (r.gpus === 1 && image && !image.gpu) {
    errors.gpus = `The ${image.label} image has no GPU support.`;
  }
  return errors;
}

/** A job name's problem, or null: 1 to 80 characters after trimming, no control characters. */
export function checkName(name: string): string | null {
  const t = name.trim();
  if (!t) return 'Give the job a name.';
  if (t.length > 80) return 'Keep the name to 80 characters.';
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(t)) return 'The name cannot contain control characters.';
  return null;
}

export function hasEntryExtension(path: string, extensions: readonly string[]): boolean {
  const lower = path.toLowerCase();
  return extensions.some(ext => lower.endsWith(ext));
}

const SEGMENT = /^[A-Za-z0-9_][A-Za-z0-9._ -]{0,127}$/;

/** A file name made safe as one path segment (section 4.6 rules). */
export function safeFileName(name: string): string {
  let s = name.replace(/[^A-Za-z0-9._ -]/g, '_').slice(0, 128);
  if (!s || !/^[A-Za-z0-9_]/.test(s)) s = `_${s}`.slice(0, 128);
  return SEGMENT.test(s) ? s : '_';
}

/**
 * Arguments as typed into one line, split the way a shell would for plain
 * cases: whitespace separates, single or double quotes keep spaces.
 */
export function parseArgs(line: string): string[] {
  const out: string[] = [];
  let cur = '';
  let quote: '"' | "'" | null = null;
  let has = false;
  for (const ch of line) {
    if (quote) {
      if (ch === quote) quote = null;
      else cur += ch;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
      has = true;
    } else if (/\s/.test(ch)) {
      if (has || cur) out.push(cur);
      cur = '';
      has = false;
    } else {
      cur += ch;
    }
  }
  if (has || cur) out.push(cur);
  return out;
}

/** The inverse of parseArgs, for showing a job's arguments in the field. */
export function joinArgs(args: string[]): string {
  return args.map(a => (a === '' || /[\s"']/.test(a) ? (a.includes('"') ? `'${a}'` : `"${a}"`) : a)).join(' ');
}

export function checkArgs(args: string[]): string | null {
  if (args.length > 32) return 'Use at most 32 arguments.';
  if (args.some(a => a.length > 256)) return 'Each argument can be at most 256 characters.';
  return null;
}

// ── File previews ────────────────────────────────────────────────────────────

const TEXT_MAX = 1024 * 1024;
const IMAGE_MAX = 10 * 1024 * 1024;
export const CSV_ROWS = 200;

export type PreviewKind = 'text' | 'csv' | 'image';

export function previewKind(f: JobFile): PreviewKind | null {
  const lower = f.path.toLowerCase();
  if (/\.(png|jpe?g|svg)$/.test(lower)) return f.size <= IMAGE_MAX ? 'image' : null;
  if (f.size > TEXT_MAX) return null;
  if (/\.(csv|tsv)$/.test(lower)) return 'csv';
  if (/\.(txt|log|md|json|py|sh|out|err|yaml|yml|dat|xyz)$/.test(lower) || lower === 'out/exit_code') return 'text';
  return null;
}

/** The first rows of a CSV (or TSV), quotes understood, at most CSV_ROWS. */
export function parseCsv(text: string, tab = false): string[][] {
  const sep = tab ? '\t' : ',';
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < text.length && rows.length < CSV_ROWS; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"' && cell === '') {
      quoted = true;
    } else if (ch === sep) {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += ch;
    }
  }
  if ((cell || row.length) && rows.length < CSV_ROWS) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

/** MB as GB (1 GB = 1024 MB), at most one decimal. */
export function formatGb(mb: number): string {
  return String(Math.round((mb / 1024) * 10) / 10);
}

/** The fill: the accent, warning from 75 %, error from 90 %. */
/** Why a node takes no new jobs, from its SLURM state ('IDLE+DRAIN', 'DOWN*',
 *  'MIXED+MAINT'), or null when it is plainly up. Such a node reports nothing
 *  allocated, which would otherwise read as free. A trailing '*' means the
 *  node is not responding. */
export function nodeUnavailable(state: string | null | undefined): { label: string; tone: string } | null {
  const raw = (state ?? '').toUpperCase();
  const flags = raw.split('+').map(f => f.replace(/[^A-Z_]/g, ''));
  if (flags.some(f => f === 'DOWN' || f === 'FAIL' || f === 'FAILING' || f === 'NOT_RESPONDING') || /\*/.test(raw)) {
    return { label: 'down', tone: 'bg-error/10 text-error' };
  }
  if (flags.some(f => f === 'DRAIN' || f === 'DRAINING' || f === 'DRAINED')) {
    return { label: 'draining, not taking jobs', tone: 'bg-warning/15 text-warning' };
  }
  if (flags.some(f => f === 'MAINT')) {
    return { label: 'maintenance, not taking jobs', tone: 'bg-warning/15 text-warning' };
  }
  return null;
}

export function meterTone(pct: number): string {
  if (pct >= 90) return 'bg-error';
  if (pct >= 75) return 'bg-warning';
  return 'bg-accent';
}
