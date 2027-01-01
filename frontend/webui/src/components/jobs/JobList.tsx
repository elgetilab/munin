// The user's jobs, newest first: state, runtime, queue position and size, with
// a state filter. Read again every 10 s while one of them is queued or running.

import { useEffect, useRef, useState } from 'react';
import { fetchJobs } from '../../lib/jobsApi';
import { formatBytes, formatDuration, formatTime, isActive, runtimeSeconds } from '../../lib/jobsFormat';
import type { Job, JobListFilter } from '../../lib/jobsTypes';
import { isModifiedClick } from '../../lib/nav';
import { appUrl } from '../../lib/base';
import { ErrorNotice } from '../ui/ErrorNotice';
import { useNow, usePolling } from './jobsHooks';
import { CARD, SECONDARY, StateBadge } from './jobsUi';

export const LIST_POLL_MS = 10_000;
const PAGE = 50;

const FILTERS: { value: JobListFilter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'active', label: 'Queued and running' },
  { value: 'ended', label: 'Ended' },
  { value: 'draft', label: 'Drafts' },
];

export function JobList({ onOpen, refreshKey = 0 }: { onOpen: (id: string) => void; refreshKey?: number }) {
  const [filter, setFilter] = useState<JobListFilter>('all');
  const [result, setResult] = useState<{ key: string; jobs: Job[]; next: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const key = `${filter}:${refreshKey}:${attempt}`;
  const latest = useRef(key);
  useEffect(() => { latest.current = key; }, [key]);

  useEffect(() => {
    let cancelled = false;
    fetchJobs({ state: filter, limit: PAGE })
      .then(list => {
        if (cancelled) return;
        setResult({ key, jobs: list.jobs, next: list.next_before });
        setError(null);
      })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load your jobs.'); });
    return () => { cancelled = true; };
  }, [filter, key]);

  const current = result?.key === key ? result : null;
  const jobs = current?.jobs ?? [];
  const anyActive = jobs.some(j => isActive(j.state));
  const now = useNow(jobs.some(j => j.state === 'running'));

  // A refresh reads as many rows as are showing, so Load more is not undone.
  usePolling(() => {
    if (!current) return;
    const asked = key;
    fetchJobs({ state: filter, limit: Math.min(200, Math.max(PAGE, current.jobs.length)) })
      .then(list => {
        if (latest.current !== asked) return;
        setResult({ key: asked, jobs: list.jobs, next: list.next_before });
      })
      .catch(() => { /* the next poll tries again */ });
  }, anyActive ? LIST_POLL_MS : null);

  const loadMore = async () => {
    if (!current?.next) return;
    const asked = key;
    setLoadingMore(true);
    try {
      const list = await fetchJobs({ state: filter, limit: PAGE, before: current.next });
      if (latest.current === asked) {
        setResult(r => (r && r.key === asked ? { key: asked, jobs: [...r.jobs, ...list.jobs], next: list.next_before } : r));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load more jobs.');
    } finally {
      setLoadingMore(false);
    }
  };

  return (
    <section aria-labelledby="jobs-list-title">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h3 id="jobs-list-title" className="text-sm font-semibold text-text-primary">Your jobs</h3>
        <div role="group" aria-label="Show jobs" className="flex flex-wrap gap-1">
          {FILTERS.map(f => (
            <button
              key={f.value}
              type="button"
              onClick={() => setFilter(f.value)}
              aria-pressed={filter === f.value}
              className={`px-2.5 py-1 max-md:min-h-11 max-md:min-w-11 rounded-lg text-xs cursor-pointer transition-colors border ${
                filter === f.value
                  ? 'bg-accent/20 text-accent border-accent'
                  : 'bg-bg-tertiary text-text-secondary border-border hover:text-text-primary'
              }`}
            >{f.label}</button>
          ))}
        </div>
      </div>

      {error && <ErrorNotice message={error} onRetry={() => { setError(null); setAttempt(a => a + 1); }} className="mb-3" />}

      {!current && !error ? (
        <p className="text-sm text-text-secondary py-6 text-center">Loading your jobs...</p>
      ) : current && jobs.length === 0 ? (
        <p className={`${CARD} px-4 py-8 text-sm text-text-secondary text-center`}>
          {filter === 'all' ? 'No jobs yet. Start one with New job.' : 'No jobs match this filter.'}
        </p>
      ) : current && (
        <div className={`${CARD} overflow-x-auto`}>
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-text-secondary text-xs">
                <th className="px-4 py-2 font-medium">Name</th>
                <th className="px-4 py-2 font-medium">State</th>
                <th className="px-4 py-2 font-medium text-right">Runtime</th>
                <th className="px-4 py-2 font-medium text-right">Queue</th>
                <th className="px-4 py-2 font-medium text-right">Size</th>
                <th className="px-4 py-2 font-medium hidden md:table-cell">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {jobs.map(job => (
                <tr key={job.id}>
                  <td className="px-4 py-2.5 max-w-[16rem]">
                    <a
                      href={appUrl(`/compute/${job.id}`)}
                      onClick={e => {
                        if (isModifiedClick(e)) return;
                        e.preventDefault();
                        onOpen(job.id);
                      }}
                      className="text-text-primary hover:text-accent hover:underline truncate block"
                    >{job.name}</a>
                  </td>
                  <td className="px-4 py-2.5"><StateBadge state={job.state} /></td>
                  <td className="px-4 py-2.5 text-right text-xs text-text-secondary tabular-nums whitespace-nowrap">
                    {job.started_at || job.usage ? formatDuration(runtimeSeconds(job, now)) : '-'}
                  </td>
                  <td className="px-4 py-2.5 text-right text-xs text-text-secondary tabular-nums">
                    {job.state === 'queued' && job.queue_position ? `#${job.queue_position}` : '-'}
                  </td>
                  <td className="px-4 py-2.5 text-right text-xs text-text-secondary tabular-nums whitespace-nowrap">
                    {formatBytes(job.input_bytes + (job.output_bytes ?? 0))}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-text-secondary whitespace-nowrap hidden md:table-cell">{formatTime(job.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {current?.next && (
        <div className="flex justify-center py-3">
          <button type="button" onClick={loadMore} disabled={loadingMore} className={`${SECONDARY} text-xs`}>
            {loadingMore ? 'Loading...' : 'Load more'}
          </button>
        </div>
      )}
    </section>
  );
}
