// Admin: Munin jobs. Capacity, the uid pool and sleipnir; whether jobs are
// accepted, with a notice; every user's jobs with Cancel; per-user limits and
// a pause switch.

import { useEffect, useId, useState } from 'react';
import {
  adminCancelJob, fetchAdminJobs, fetchAdminJobsStatus, fetchJobUser, fetchJobUsers, releasePoolUser,
  updateJobsSettings, updateJobUser,
} from '../../lib/jobsApi';
import {
  formatDuration, formatMinutes, formatTime, isActive, runtimeSeconds, STATE_LABELS,
} from '../../lib/jobsFormat';
import type {
  AdminJob, AdminJobsStatus, JobLimits, JobUserList, LimitOverrides, UserJobSettings,
} from '../../lib/jobsTypes';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { ErrorNotice } from '../ui/ErrorNotice';
import { describePerson, usePeople, type People } from './people';
import { useNow, usePolling } from '../jobs/jobsHooks';
import { CARD, DANGER, FIELD_ERROR, HINT, INPUT, INPUT_INVALID, LABEL, PRIMARY, SECONDARY, StateBadge } from '../jobs/jobsUi';

export const ADMIN_POLL_MS = 15_000;

// What an admin override may be at most: the ceiling of all Munin jobs together.
const OVERRIDE_FIELDS: { key: keyof LimitOverrides; label: string; min: number; max: number; unit: string }[] = [
  { key: 'max_active', label: 'Queued + running jobs', min: 0, max: 8, unit: '' },
  { key: 'max_gpu_jobs', label: 'GPU jobs', min: 0, max: 1, unit: '' },
  { key: 'max_cpus', label: 'CPUs per job', min: 1, max: 8, unit: '' },
  { key: 'max_mem_gb', label: 'Memory per job (GB)', min: 1, max: 48, unit: ' GB' },
  { key: 'max_time_min', label: 'Time per job (minutes)', min: 1, max: 240, unit: ' min' },
];

const STATE_FILTERS = ['active', 'all', 'ended', 'draft', 'queued', 'running', 'done', 'failed', 'cancelled', 'timeout', 'oom', 'expired'];

export function JobsTab() {
  return (
    <div className="space-y-8">
      <StatusSection />
      <JobsSection />
      <UsersSection />
    </div>
  );
}

// ── Status, accepting and notice ─────────────────────────────────────────────

function StatusSection() {
  const [status, setStatus] = useState<AdminJobsStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    fetchAdminJobsStatus()
      .then(s => { if (!cancelled) { setStatus(s); setError(null); } })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the job status.'); });
    return () => { cancelled = true; };
  }, [attempt]);
  usePolling(() => setAttempt(a => a + 1), ADMIN_POLL_MS);

  if (!status) {
    return error
      ? <ErrorNotice message={error} onRetry={() => setAttempt(a => a + 1)} />
      : <p className="text-sm text-text-secondary">Loading the job status...</p>;
  }
  const c = status.capacity;
  const node = status.node;
  return (
    <section aria-labelledby="jobs-status-title" className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-2">
        <h3 id="jobs-status-title" className="text-sm font-semibold text-text-primary flex-1">Capacity</h3>
        <span className="text-xs text-text-secondary">
          Backend: {status.backend === 'fake' ? 'fake (test mode)' : 'SLURM'} · next maintenance {formatTime(status.next_drain)}
        </span>
      </div>
      {error && <ErrorNotice message={`Could not refresh: ${error}`} onRetry={() => setAttempt(a => a + 1)} />}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Stat label="CPUs in use" value={`${c.cpus_used} / ${c.cpus_total}`} />
        <Stat label="Memory in use" value={`${c.mem_gb_used} / ${c.mem_gb_total} GB`} />
        <Stat label="GPUs in use" value={`${c.gpus_used} / ${c.gpus_total}`} />
        <Stat label="Queued / running" value={`${c.queued} / ${c.running}`} />
        <Stat label="Free job accounts" value={`${status.pool.free} / ${status.pool.size}`} />
        <Stat label="Leased accounts" value={String(status.pool.leased)} />
        <Stat label="Quarantined" value={String(status.pool.quarantined.length)} warn={status.pool.quarantined.length > 0} />
        <Stat
          label={node ? `${node.name} (${node.state.toLowerCase()})` : 'Node'}
          value={node ? `${node.cpus_alloc} / ${node.cpus_total} CPUs${node.cpu_load !== null ? `, load ${node.cpu_load.toFixed(1)}` : ''}` : 'No answer'}
        />
      </div>
      {status.pool.quarantined.length > 0 && (
        <Quarantine items={status.pool.quarantined} onReleased={() => setAttempt(a => a + 1)} />
      )}
      <AcceptingForm key={`${status.accepting}:${status.notice ?? ''}`} accepting={status.accepting} notice={status.notice} onSaved={() => setAttempt(a => a + 1)} />
    </section>
  );
}

function Stat({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className={`${CARD} px-4 py-3`}>
      <div className={`text-lg font-semibold tabular-nums ${warn ? 'text-warning' : 'text-text-primary'}`}>{value}</div>
      <div className="text-xs text-text-secondary">{label}</div>
    </div>
  );
}

function Quarantine({ items, onReleased }: { items: AdminJobsStatus['pool']['quarantined']; onReleased: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const release = async (user: string) => {
    setBusy(user);
    setMessage(null);
    try {
      const r = await releasePoolUser(user);
      setMessage(r.state === 'free' ? `${user} is free again.` : `${user} is still quarantined.`);
      onReleased();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : 'Could not release the account.');
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className={`${CARD} p-3`}>
      <h4 className="text-xs font-medium text-text-secondary mb-2">Quarantined job accounts</h4>
      <ul className="divide-y divide-border">
        {items.map(q => (
          <li key={q.user} className="flex flex-wrap items-center gap-3 py-2 text-sm">
            <span className="font-mono text-xs text-text-primary">{q.user} ({q.uid})</span>
            <span className="flex-1 text-xs text-text-secondary">{q.note ?? 'No note'} · since {formatTime(q.since)}{q.job_id ? ` · job ${q.job_id}` : ''}</span>
            <button type="button" onClick={() => release(q.user)} disabled={busy === q.user} className={`${SECONDARY} text-xs`}>
              {busy === q.user ? 'Checking...' : 'Check and release'}
            </button>
          </li>
        ))}
      </ul>
      {message && <p role="status" className="text-xs text-text-secondary mt-2">{message}</p>}
    </div>
  );
}

function AcceptingForm({ accepting, notice, onSaved }: { accepting: boolean; notice: string | null; onSaved: () => void }) {
  const id = useId();
  const [open, setOpen] = useState(accepting);
  const [text, setText] = useState(notice ?? '');
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState<string | null>(null);
  const changed = open !== accepting || text.trim() !== (notice ?? '');
  const tooLong = text.length > 500;

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await updateJobsSettings({ accepting: open, notice: text.trim() || null });
      setStatus('Saved');
      onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`${CARD} p-4 space-y-3`}>
      <label className="flex items-center gap-2 text-sm text-text-primary cursor-pointer">
        <input type="checkbox" checked={open} onChange={e => setOpen(e.target.checked)} className="accent-[var(--color-accent)]" />
        Accept new compute jobs
      </label>
      <p className={HINT}>Closing does not stop running jobs. Queued jobs wait until jobs open again.</p>
      <div>
        <label htmlFor={`${id}-notice`} className={LABEL}>Notice on the Compute page (optional)</label>
        <textarea
          id={`${id}-notice`}
          value={text}
          onChange={e => setText(e.target.value)}
          rows={2}
          aria-invalid={tooLong}
          placeholder="e.g. Jobs are closed until Tuesday for a cluster upgrade."
          className={`${INPUT} resize-none ${tooLong ? INPUT_INVALID : ''}`}
        />
        <p className={tooLong ? FIELD_ERROR : HINT}>{text.length} / 500 characters</p>
      </div>
      <div className="flex items-center gap-3">
        <button type="button" onClick={save} disabled={!changed || saving || tooLong} className={PRIMARY}>
          {saving ? 'Saving...' : 'Save'}
        </button>
        <span role="status" className="text-sm text-text-secondary">{changed ? '' : status}</span>
      </div>
      {error && <ErrorNotice message={error} />}
    </div>
  );
}

// ── All jobs ─────────────────────────────────────────────────────────────────

function usePersonOf() {
  const people = usePeople();
  return (key: string, email: string | null) => (people ? describePerson(people, key, email) : { name: email ?? key, detail: key });
}

/** Picks a user of a host application, whose keys nobody knows by heart. */
function PersonSelect({ id, people, value, onChange, none }: {
  id: string; people: People; value: string; onChange: (key: string) => void; none: string;
}) {
  return (
    <select id={id} value={value} onChange={e => onChange(e.target.value)} className={`${INPUT} w-48 cursor-pointer`}>
      <option value="">{none}</option>
      {(people.users ?? []).map(u => <option key={u.key} value={u.key}>{u.email ? `${u.name} (${u.email})` : u.name}</option>)}
    </select>
  );
}

function JobsSection() {
  const people = usePeople();
  const personOf = usePersonOf();
  const id = useId();
  const [state, setState] = useState('active');
  const [userInput, setUserInput] = useState('');
  const [user, setUser] = useState('');
  const [result, setResult] = useState<{ key: string; jobs: AdminJob[]; next: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [pending, setPending] = useState<AdminJob | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const key = `${state}:${user}:${attempt}`;

  useEffect(() => {
    let cancelled = false;
    fetchAdminJobs({ state, user: user || undefined, limit: 100 })
      .then(list => { if (!cancelled) { setResult({ key, jobs: list.jobs, next: list.next_before }); setError(null); } })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the jobs.'); });
    return () => { cancelled = true; };
  }, [state, user, key]);

  const jobs = result?.jobs ?? [];
  const anyActive = jobs.some(j => isActive(j.state));
  usePolling(() => setAttempt(a => a + 1), anyActive ? ADMIN_POLL_MS : null);
  const now = useNow(jobs.some(j => j.state === 'running'), 5000);

  const loadMore = async () => {
    if (!result?.next) return;
    try {
      const list = await fetchAdminJobs({ state, user: user || undefined, limit: 100, before: result.next });
      setResult(r => (r ? { ...r, jobs: [...r.jobs, ...list.jobs], next: list.next_before } : r));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load more jobs.');
    }
  };

  const cancel = async () => {
    if (!pending) return;
    try {
      const j = await adminCancelJob(pending.id);
      setResult(r => (r ? { ...r, jobs: r.jobs.map(x => (x.id === j.id ? j : x)) } : r));
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not cancel the job.');
    } finally {
      setPending(null);
    }
  };

  return (
    <section aria-labelledby={`${id}-title`} className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <h3 id={`${id}-title`} className="text-sm font-semibold text-text-primary flex-1">Compute jobs</h3>
        <div>
          <label htmlFor={`${id}-state`} className="block text-xs text-text-secondary mb-1">State</label>
          <select id={`${id}-state`} value={state} onChange={e => setState(e.target.value)} className={`${INPUT} w-auto cursor-pointer`}>
            {STATE_FILTERS.map(s => (
              <option key={s} value={s}>
                {s === 'active' ? 'Queued and running' : s === 'all' ? 'All' : s === 'ended' ? 'Ended' : STATE_LABELS[s as keyof typeof STATE_LABELS] ?? s}
              </option>
            ))}
          </select>
        </div>
        <form
          onSubmit={e => { e.preventDefault(); setUser(userInput.trim()); }}
          className="flex items-end gap-2"
        >
          <div>
            <label htmlFor={`${id}-user`} className="block text-xs text-text-secondary mb-1">{people ? 'User' : 'User key'}</label>
            {people
              ? <PersonSelect id={`${id}-user`} people={people} value={userInput} onChange={setUserInput} none="Everybody" />
              : <input id={`${id}-user`} value={userInput} onChange={e => setUserInput(e.target.value)} placeholder="u12" className={`${INPUT} w-28`} />}
          </div>
          <button type="submit" className={`${SECONDARY} text-xs`}>Filter</button>
        </form>
      </div>
      {error && <ErrorNotice message={error} onRetry={() => setAttempt(a => a + 1)} />}
      {actionError && <ErrorNotice message={actionError} onDismiss={() => setActionError(null)} />}
      <div className={`${CARD} overflow-x-auto`}>
        <table className="w-full text-sm" aria-label="Compute jobs">
          <thead>
            <tr className="border-b border-border text-left text-text-secondary text-xs">
              <th className="px-3 py-2 font-medium">Job</th>
              <th className="px-3 py-2 font-medium">User</th>
              <th className="px-3 py-2 font-medium">State</th>
              <th className="px-3 py-2 font-medium">Resources</th>
              <th className="px-3 py-2 font-medium text-right">Runtime</th>
              <th className="px-3 py-2 font-medium hidden md:table-cell">Cluster</th>
              <th className="px-3 py-2"><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {jobs.map(j => (
              <tr key={j.id}>
                <td className="px-3 py-2 max-w-[12rem]">
                  <div className="text-text-primary truncate">{j.name}</div>
                  <div className="text-[11px] text-text-secondary font-mono">{j.id} · {j.image}</div>
                </td>
                <td className="px-3 py-2 max-w-[12rem]">
                  <div className="text-text-primary truncate text-xs">{personOf(j.user_key, j.user_email).name}</div>
                  <div className="text-[11px] text-text-secondary truncate">{personOf(j.user_key, j.user_email).detail}</div>
                </td>
                <td className="px-3 py-2">
                  <StateBadge state={j.state} />
                  {j.state === 'queued' && j.queue_position && <div className="text-[11px] text-text-secondary mt-0.5">#{j.queue_position}{j.wait_reason ? `, ${j.wait_reason}` : ''}</div>}
                  {j.cancel_requested && isActive(j.state) && <div className="text-[11px] text-text-secondary mt-0.5">cancelling</div>}
                </td>
                <td className="px-3 py-2 text-xs text-text-secondary whitespace-nowrap">
                  {j.resources.cpus} CPU, {j.resources.mem_gb} GB{j.resources.gpus ? ', GPU' : ''}, {formatMinutes(j.resources.time_min)}
                </td>
                <td className="px-3 py-2 text-right text-xs text-text-secondary tabular-nums whitespace-nowrap">
                  {j.started_at || j.usage ? formatDuration(runtimeSeconds(j, now)) : '-'}
                </td>
                <td className="px-3 py-2 text-[11px] text-text-secondary font-mono hidden md:table-cell whitespace-nowrap">
                  {j.pool_user ?? '-'}{j.slurm_job_id ? ` · ${j.slurm_job_id}` : ''}
                </td>
                <td className="px-3 py-2 text-right">
                  {isActive(j.state) && !j.cancel_requested && (
                    <button type="button" onClick={() => setPending(j)} aria-label={`Cancel ${j.name}`} className={`${DANGER} text-xs py-1`}>Cancel</button>
                  )}
                </td>
              </tr>
            ))}
            {result && jobs.length === 0 && (
              <tr><td colSpan={7} className="px-3 py-6 text-center text-text-secondary text-sm">No jobs match.</td></tr>
            )}
            {!result && !error && (
              <tr><td colSpan={7} className="px-3 py-6 text-center text-text-secondary text-sm">Loading...</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {result?.next && (
        <div className="flex justify-center"><button type="button" onClick={loadMore} className={`${SECONDARY} text-xs`}>Load more</button></div>
      )}
      {pending && (
        <ConfirmDialog
          title={`Cancel "${pending.name}"?`}
          confirmLabel="Cancel job"
          busyLabel="Cancelling..."
          onConfirm={cancel}
          onCancel={() => setPending(null)}
        >
          The job of {personOf(pending.user_key, pending.user_email).name} stops now.{pending.notify ? ' They get an email that an admin cancelled it.' : ''}
        </ConfirmDialog>
      )}
    </section>
  );
}

// ── Per-user limits and pause ────────────────────────────────────────────────

function limitsSummary(l: JobLimits): string {
  return `${l.max_active} jobs, ${l.max_gpu_jobs} GPU, ${l.max_cpus} CPUs, ${l.max_mem_gb} GB, ${formatMinutes(l.max_time_min)}`;
}

function UsersSection() {
  const people = usePeople();
  const personOf = usePersonOf();
  const id = useId();
  const [list, setList] = useState<JobUserList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [editing, setEditing] = useState<string | null>(null);
  const [lookup, setLookup] = useState('');
  const [lookupError, setLookupError] = useState<string | null>(null);
  const [extra, setExtra] = useState<UserJobSettings | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchJobUsers()
      .then(l => { if (!cancelled) { setList(l); setError(null); } })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the users.'); });
    return () => { cancelled = true; };
  }, [attempt]);

  const open = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = lookup.trim();
    if (!key) return;
    setLookupError(null);
    try {
      const u = await fetchJobUser(key);
      if (!list?.users.some(x => x.user_key === u.user_key)) setExtra(u);
      setEditing(u.user_key);
    } catch (err) {
      setLookupError(err instanceof Error ? err.message : 'Could not load that user.');
    }
  };

  const saved = (u: UserJobSettings) => {
    setList(l => (l ? { ...l, users: l.users.some(x => x.user_key === u.user_key) ? l.users.map(x => (x.user_key === u.user_key ? u : x)) : [...l.users, u] } : l));
    setExtra(null);
    setEditing(null);
  };

  const users = [...(list?.users ?? []), ...(extra && !list?.users.some(x => x.user_key === extra.user_key) ? [extra] : [])];

  return (
    <section aria-labelledby={`${id}-title`} className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex-1">
          <h3 id={`${id}-title`} className="text-sm font-semibold text-text-primary">Limits per user</h3>
          {list && <p className={HINT}>Defaults: {limitsSummary(list.defaults)}. Users with settings or a job in the last 30 days.</p>}
        </div>
        <form onSubmit={open} className="flex items-end gap-2">
          <div>
            <label htmlFor={`${id}-lookup`} className="block text-xs text-text-secondary mb-1">Another user</label>
            {people
              ? <PersonSelect id={`${id}-lookup`} people={people} value={lookup} onChange={setLookup} none="Choose" />
              : <input id={`${id}-lookup`} value={lookup} onChange={e => setLookup(e.target.value)} placeholder="user key, e.g. u12" className={`${INPUT} w-40`} />}
          </div>
          <button type="submit" className={`${SECONDARY} text-xs`}>Open</button>
        </form>
      </div>
      {lookupError && <ErrorNotice message={lookupError} onDismiss={() => setLookupError(null)} />}
      {error && <ErrorNotice message={error} onRetry={() => setAttempt(a => a + 1)} />}
      {!list && !error && <p className="text-sm text-text-secondary">Loading...</p>}
      {list && (
        <ul aria-label="Users with job settings" className={`${CARD} divide-y divide-border`}>
          {users.length === 0 && <li className="px-4 py-6 text-center text-sm text-text-secondary">Nobody has used jobs yet.</li>}
          {users.map(u => (
            <li key={u.user_key} className="px-4 py-3">
              <div className="flex flex-wrap items-center gap-3">
                <div className="flex-1 min-w-0">
                  <div className="text-sm text-text-primary truncate">
                    {personOf(u.user_key, u.user_email).name}
                    {u.paused && <span className="ml-2 text-[11px] px-1.5 py-0.5 rounded bg-warning/15 text-warning">Paused</span>}
                  </div>
                  <div className="text-[11px] text-text-secondary">
                    {people ? '' : `${u.user_key} · `}{u.active} active · {u.jobs_30d} in 30 days · {limitsSummary(u.effective)}
                    {u.note ? ` · ${u.note}` : ''}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setEditing(editing === u.user_key ? null : u.user_key)}
                  aria-expanded={editing === u.user_key}
                  aria-label={`Edit limits of ${personOf(u.user_key, u.user_email).name}`}
                  className={`${SECONDARY} text-xs`}
                >{editing === u.user_key ? 'Close' : 'Edit'}</button>
              </div>
              {editing === u.user_key && (
                <UserEditor user={u} defaults={list.defaults} onSaved={saved} onCancel={() => setEditing(null)} />
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function UserEditor({ user, defaults, onSaved, onCancel }: {
  user: UserJobSettings;
  defaults: JobLimits;
  onSaved: (u: UserJobSettings) => void;
  onCancel: () => void;
}) {
  const people = usePeople();
  const id = useId();
  const [paused, setPaused] = useState(user.paused);
  const [values, setValues] = useState<Record<keyof LimitOverrides, string>>(() => {
    const v = {} as Record<keyof LimitOverrides, string>;
    for (const f of OVERRIDE_FIELDS) v[f.key] = user.overrides[f.key] === null ? '' : String(user.overrides[f.key]);
    return v;
  });
  const [note, setNote] = useState(user.note ?? '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const errors: Partial<Record<keyof LimitOverrides, string>> = {};
  for (const f of OVERRIDE_FIELDS) {
    const raw = values[f.key].trim();
    if (raw === '') continue;
    const n = Number(raw);
    if (!Number.isInteger(n) || n < f.min || n > f.max) errors[f.key] = `${f.min} to ${f.max}, or empty for the default.`;
  }
  const invalid = Object.keys(errors).length > 0;

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    setSaving(true);
    setError(null);
    const overrides: Partial<LimitOverrides> = {};
    for (const f of OVERRIDE_FIELDS) {
      const raw = values[f.key].trim();
      overrides[f.key] = raw === '' ? null : Number(raw);
    }
    try {
      const u = await updateJobUser(user.user_key, { paused, overrides, note: note.trim() || null });
      onSaved(u);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={save} noValidate className="mt-3 space-y-3 border-t border-border pt-3">
      <label className="flex items-center gap-2 text-sm text-text-primary cursor-pointer">
        <input type="checkbox" checked={paused} onChange={e => setPaused(e.target.checked)} className="accent-[var(--color-accent)]" />
        Pause this user's jobs (no new drafts or submits; running jobs carry on)
      </label>
      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {OVERRIDE_FIELDS.map(f => (
          <div key={f.key}>
            <label htmlFor={`${id}-${f.key}`} className="block text-xs text-text-secondary mb-1">{f.label}</label>
            <input
              id={`${id}-${f.key}`}
              type="number"
              inputMode="numeric"
              min={f.min}
              max={f.max}
              value={values[f.key]}
              onChange={e => setValues(v => ({ ...v, [f.key]: e.target.value }))}
              placeholder={`default ${defaults[f.key]}`}
              aria-invalid={!!errors[f.key]}
              className={`${INPUT} tabular-nums ${errors[f.key] ? INPUT_INVALID : ''}`}
            />
            {errors[f.key] && <p className={FIELD_ERROR}>{errors[f.key]}</p>}
          </div>
        ))}
      </div>
      <div>
        <label htmlFor={`${id}-note`} className="block text-xs text-text-secondary mb-1">Note (admins only)</label>
        <input id={`${id}-note`} value={note} onChange={e => setNote(e.target.value)} className={INPUT} />
      </div>
      {user.updated_by && <p className={HINT}>Last changed by {people ? describePerson(people, user.updated_by, user.updated_by).name : user.updated_by}, {formatTime(user.updated_at)}.</p>}
      {error && <ErrorNotice message={error} />}
      <div className="flex gap-2">
        <button type="submit" disabled={saving || invalid} className={PRIMARY}>{saving ? 'Saving...' : 'Save'}</button>
        <button type="button" onClick={onCancel} className={SECONDARY}>Cancel</button>
      </div>
    </form>
  );
}
