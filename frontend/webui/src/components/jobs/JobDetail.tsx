// One job: its state and why, the queue position, timings, resources asked
// for and used, the live log, the files, and Cancel / Run again with changes /
// Delete files. A draft opens in the form instead.

import { useEffect, useState } from 'react';
import { cancelJob, deleteJob, fetchJob, JobsApiError, rerunJob } from '../../lib/jobsApi';
import {
  formatBytes, formatDuration, formatMinutes, formatTime, isActive, isEnded, joinArgs, reasonText, runtimeSeconds, waitText,
} from '../../lib/jobsFormat';
import type { Job, JobOptions } from '../../lib/jobsTypes';
import { appUrl } from '../../lib/base';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { ErrorNotice } from '../ui/ErrorNotice';
import { JobFiles } from './JobFiles';
import { JobLog } from './JobLog';
import { NewJobForm } from './NewJobForm';
import { useNow, usePolling } from './jobsHooks';
import { CARD, DANGER, NOTE_INFO, PRIMARY, SECONDARY, StateBadge } from './jobsUi';

export const DETAIL_POLL_RUNNING_MS = 3000;
export const DETAIL_POLL_QUEUED_MS = 10_000;

export function JobDetail({ jobId, options, onNavigate, onChanged }: {
  jobId: string;
  options: JobOptions | null;
  onNavigate: (route: string | null) => void;
  /** Something changed the user's counts (cancel, submit): options are read again. */
  onChanged: () => void;
}) {
  const [job, setJob] = useState<Job | null>(null);
  const [loadError, setLoadError] = useState<JobsApiError | Error | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<'cancel' | 'delete' | null>(null);
  const [rerunning, setRerunning] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchJob(jobId)
      .then(j => { if (!cancelled) { setJob(j); setLoadError(null); } })
      .catch(e => { if (!cancelled) setLoadError(e instanceof Error ? e : new Error('Could not load the job.')); });
    return () => { cancelled = true; };
  }, [jobId, attempt]);

  const refresh = async () => {
    try {
      const was = job?.state;
      const j = await fetchJob(jobId);
      setJob(j);
      if (was && isActive(was) && !isActive(j.state)) onChanged();
    } catch {
      // The next poll tries again; a lasting failure shows on the next load.
    }
  };
  const pollMs = job?.state === 'running' ? DETAIL_POLL_RUNNING_MS : job?.state === 'queued' ? DETAIL_POLL_QUEUED_MS : null;
  usePolling(() => { void refresh(); }, pollMs);
  const now = useNow(job?.state === 'running');

  if (loadError) {
    const notFound = loadError instanceof JobsApiError && loadError.status === 404;
    return (
      <div className="space-y-3">
        <ErrorNotice
          message={notFound ? 'This job was not found. It may belong to someone else or have been removed.' : loadError.message}
          onRetry={notFound ? undefined : () => setAttempt(a => a + 1)}
        />
        <button type="button" onClick={() => onNavigate(null)} className={SECONDARY}>All jobs</button>
      </div>
    );
  }
  if (!job) return <p className="text-sm text-text-secondary py-8 text-center">Loading the job...</p>;

  if (job.state === 'draft') {
    if (!options) return <p className="text-sm text-text-secondary py-8 text-center">Loading...</p>;
    return (
      <NewJobForm
        key={job.id}
        options={options}
        draft={job}
        onSubmitted={j => { setJob(j); onChanged(); }}
        onClose={() => { onChanged(); onNavigate(null); }}
      />
    );
  }

  const doCancel = async () => {
    try {
      const j = await cancelJob(job.id);
      setJob(j);
      onChanged();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not cancel the job.');
    } finally {
      setConfirm(null);
    }
  };
  const doDelete = async () => {
    try {
      const j = await deleteJob(job.id);
      if (j) setJob(j);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not delete the files.');
    } finally {
      setConfirm(null);
    }
  };
  const doRerun = async () => {
    setRerunning(true);
    setActionError(null);
    try {
      const copy = await rerunJob(job.id);
      onChanged();
      onNavigate(copy.id);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Could not copy the job.');
    } finally {
      setRerunning(false);
    }
  };

  const active = isActive(job.state);
  const ended = isEnded(job.state);
  const runtime = runtimeSeconds(job, now);
  const r = job.resources;
  const reason = reasonText(job);
  const wait = job.state === 'queued' ? waitText(job.wait_reason) : null;

  return (
    <div className="space-y-4">
      <div className={`${CARD} p-5`}>
        <div className="flex flex-wrap items-start gap-3">
          <div className="flex-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-lg font-semibold text-text-primary break-words">{job.name}</h3>
              <StateBadge state={job.state} />
            </div>
            <p className="text-xs text-text-secondary mt-1 font-mono">{job.id}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            {active && (
              <button type="button" onClick={() => setConfirm('cancel')} disabled={job.cancel_requested} className={DANGER}>
                {job.cancel_requested ? 'Cancelling...' : 'Cancel job'}
              </button>
            )}
            {(ended || job.state === 'expired') && (
              <button
                type="button"
                onClick={doRerun}
                disabled={rerunning || job.state === 'expired'}
                title={job.state === 'expired' ? 'The files of this job are gone, so it cannot be copied.' : undefined}
                className={PRIMARY}
              >{rerunning ? 'Copying...' : 'Run again with changes'}</button>
            )}
            {ended && (
              <button type="button" onClick={() => setConfirm('delete')} className={DANGER}>Delete files</button>
            )}
          </div>
        </div>

        <div role="status" className="mt-3 space-y-1 text-sm">
          {job.state === 'queued' && (
            <p className="text-text-primary">
              {job.queue_position ? `Number ${job.queue_position} in the Compute queue.` : 'Waiting to start.'}
              {wait && <span className="text-text-secondary"> {wait}</span>}
            </p>
          )}
          {job.state === 'running' && <p className="text-text-primary">Running for {formatDuration(runtime)} of its {formatMinutes(r.time_min)}.</p>}
          {job.cancel_requested && active && <p className="text-text-secondary">Cancel sent. The job stops in a moment.</p>}
          {job.state === 'done' && <p className="text-text-primary">Finished in {formatDuration(runtime)}.</p>}
          {reason && <p className={job.state === 'failed' || job.state === 'timeout' || job.state === 'oom' ? 'text-error' : 'text-text-secondary'}>{reason}</p>}
          {ended && job.expires_at && <p className="text-text-secondary">Files are kept until {formatTime(job.expires_at)}.</p>}
          {active && job.notify && <p className="text-text-secondary">You get an email when it ends.</p>}
        </div>
        {actionError && <ErrorNotice message={actionError} onDismiss={() => setActionError(null)} className="mt-3" />}
      </div>

      <dl className={`${CARD} p-5 grid gap-x-6 gap-y-3 sm:grid-cols-2 text-sm`}>
        <Item term="Image">{options?.images.find(i => i.id === job.image)?.label ?? job.image}</Item>
        <Item term="Runs">
          <span className="font-mono text-xs">{job.entry ?? '-'}{job.args.length ? ` ${joinArgs(job.args)}` : ''}</span>
        </Item>
        <Item term="Asked for">
          {r.cpus} CPU{r.cpus === 1 ? '' : 's'}, {r.mem_gb} GB memory{r.gpus ? ', 1 GPU' : ''}, {formatMinutes(r.time_min)}
        </Item>
        <Item term="Used">
          {job.usage
            ? `${formatDuration(job.usage.elapsed_s)} run, ${formatDuration(job.usage.cpu_seconds)} CPU time${job.usage.max_rss_mb !== null ? `, ${formatBytes(job.usage.max_rss_mb * 1024 * 1024)} peak memory` : ''}`
            : ended ? 'Not reported' : '-'}
        </Item>
        <Item term="Created">{formatTime(job.created_at)}</Item>
        <Item term="Submitted">{formatTime(job.submitted_at)}</Item>
        <Item term="Started">{formatTime(job.started_at)}</Item>
        <Item term="Ended">{formatTime(job.ended_at)}</Item>
        <Item term="Inputs">{formatBytes(job.input_bytes)}</Item>
        <Item term="Results">{formatBytes(job.output_bytes)}</Item>
        {job.exit_code !== null && <Item term="Exit code">{job.exit_code}</Item>}
        {job.rerun_of && (
          <Item term="Copy of">
            <a
              href={appUrl(`/compute/${job.rerun_of}`)}
              onClick={e => { e.preventDefault(); onNavigate(job.rerun_of); }}
              className="text-accent hover:underline font-mono text-xs"
            >{job.rerun_of}</a>
          </Item>
        )}
      </dl>

      {job.state === 'expired' ? (
        <p className={NOTE_INFO}>The files of this job have been deleted. Its record stays here.</p>
      ) : (
        <>
          <JobLog jobId={job.id} ended={ended} downloadable={ended} />
          {ended && <JobFiles key={job.ended_at ?? ''} jobId={job.id} />}
        </>
      )}

      {confirm === 'cancel' && (
        <ConfirmDialog title="Cancel this job?" confirmLabel="Cancel job" busyLabel="Cancelling..." onConfirm={doCancel} onCancel={() => setConfirm(null)}>
          It stops now. What it wrote so far is kept for {options?.limits.retention_days ?? 3} days.
        </ConfirmDialog>
      )}
      {confirm === 'delete' && (
        <ConfirmDialog title="Delete this job's files?" confirmLabel="Delete files" onConfirm={doDelete} onCancel={() => setConfirm(null)}>
          Its results, log and inputs are deleted now. This cannot be undone.
        </ConfirmDialog>
      )}
    </div>
  );
}

function Item({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-text-secondary">{term}</dt>
      <dd className="text-text-primary break-words">{children}</dd>
    </div>
  );
}
