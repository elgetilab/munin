// The Compute page (/compute): the list with the New job form (/compute/new),
// and one job (/compute/<id>). Follows the Knowledge page: a full page with its own path,
// kept in step with the address bar by App, Back and Forward included.

import { useEffect, useState } from 'react';
import { fetchJobOptions, JobsApiError } from '../../lib/jobsApi';
import { drainSoon, formatTime } from '../../lib/jobsFormat';
import { appUrl, pushUrl } from '../../lib/base';
import type { JobOptions } from '../../lib/jobsTypes';
import { useUiStore } from '../../stores/uiStore';
import { ErrorNotice } from '../ui/ErrorNotice';
import { ClusterLoadCard } from './ClusterLoad';
import { JobDetail } from './JobDetail';
import { JobList } from './JobList';
import { NewJobForm } from './NewJobForm';
import { ComputeMark, NOTE_INFO, NOTE_WARN, PRIMARY } from './jobsUi';

type View = { type: 'list'; form: boolean } | { type: 'detail'; id: string };

function viewFromRoute(route: string | undefined): View {
  const r = (route ?? '').replace(/^\/+|\/+$/g, '');
  if (!r) return { type: 'list', form: false };
  if (r === 'new') return { type: 'list', form: true };
  return { type: 'detail', id: r.split('/')[0] };
}

export function JobsPage({ initialRoute }: { initialRoute?: string }) {
  const setShowJobsPage = useUiStore(s => s.setShowJobsPage);
  const view = viewFromRoute(initialRoute);
  const [options, setOptions] = useState<JobOptions | null>(null);
  const [optionsError, setOptionsError] = useState<JobsApiError | Error | null>(null);
  const [optionsKey, setOptionsKey] = useState(0);
  const [listKey, setListKey] = useState(0);
  const [formKey, setFormKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    fetchJobOptions()
      .then(o => { if (!cancelled) { setOptions(o); setOptionsError(null); } })
      .catch(e => { if (!cancelled) setOptionsError(e instanceof Error ? e : new Error('Could not load the job options.')); });
    return () => { cancelled = true; };
  }, [optionsKey]);

  const navigate = (route: string | null) => {
    pushUrl(null, route ? `/compute/${route}` : '/compute');
    setShowJobsPage(route ?? true);
  };
  const changed = () => {
    setOptionsKey(k => k + 1);
    setListKey(k => k + 1);
  };

  const disabled = optionsError instanceof JobsApiError && (optionsError.code === 'jobs_disabled' || optionsError.status === 403);

  return (
    // On a phone the whole page scrolls, head included, so the list and the log
    // get the screen; from md up the head stays put and only the content scrolls.
    <div data-testid="page-scroller" className="flex-1 flex flex-col overflow-hidden max-md:overflow-y-auto">
      <div className="page-head border-b border-border">
        <div className="max-w-4xl mx-auto px-6 pt-8 pb-6 md:pt-10 md:pb-7">
          {view.type !== 'list' || view.form ? (
            <a
              href={appUrl('/compute')}
              onClick={e => { e.preventDefault(); navigate(null); }}
              className="inline-block max-md:inline-flex max-md:items-center max-md:min-h-11 max-md:-my-3 mb-3 text-text-secondary hover:text-text-primary text-sm no-underline"
            >&larr; All jobs</a>
          ) : null}
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="flex items-end gap-3 text-[28px] md:text-[34px] leading-tight font-semibold tracking-[-0.03em] text-text-primary">
                <ComputeMark className="h-9 w-[47px] md:h-11 md:w-[57px] flex-shrink-0" />
                Compute
              </h2>
              <p className="mt-2 text-[15px] text-text-secondary">Run a script or notebook on the cluster, watch its log, and download what it made.</p>
            </div>
            {view.type === 'list' && !view.form && options && (
              <button type="button" onClick={() => navigate('new')} className={PRIMARY}>New job</button>
            )}
          </div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto md:pb-16 max-md:flex-none max-md:overflow-visible max-md:pb-[env(safe-area-inset-bottom)]">
        <div className="max-w-4xl mx-auto px-6 py-6 space-y-5">
          {optionsError && (
            disabled ? (
              <p className={NOTE_INFO}>Jobs are not open to your account yet.</p>
            ) : (
              <ErrorNotice
                message={optionsError.message || 'The job service is not reachable right now.'}
                onRetry={() => setOptionsKey(k => k + 1)}
              />
            )
          )}

          {options && <Notices options={options} />}

          {!disabled && (view.type === 'detail' ? (
            <JobDetail key={view.id} jobId={view.id} options={options} onNavigate={navigate} onChanged={changed} />
          ) : (
            <>
              {view.form && options && (
                <NewJobForm
                  key={formKey}
                  options={options}
                  onSubmitted={job => { changed(); setFormKey(k => k + 1); navigate(job.id); }}
                  onClose={() => { changed(); setFormKey(k => k + 1); navigate(null); }}
                />
              )}
              {view.form && !options && !optionsError && (
                <p className="text-sm text-text-secondary py-6 text-center">Loading...</p>
              )}
              {!view.form && <ClusterLoadCard />}
              <JobList onOpen={id => navigate(id)} refreshKey={listKey} />
            </>
          ))}
        </div>
      </div>
    </div>
  );
}

function Notices({ options }: { options: JobOptions }) {
  return (
    <>
      {options.paused && (
        <p role="status" className={NOTE_WARN}>An admin has paused your jobs. Jobs you have running carry on; new ones cannot be submitted for now.</p>
      )}
      {!options.accepting ? (
        <p role="status" className={NOTE_WARN}>{options.notice || 'Compute is closed for now. Queued jobs wait and start when it opens again.'}</p>
      ) : options.notice && (
        <p role="status" className={NOTE_INFO}>{options.notice}</p>
      )}
      {options.next_drain && (
        <p className={drainSoon(options.next_drain) ? NOTE_WARN : 'text-xs text-text-secondary'}>
          The cluster has its weekly maintenance on Monday mornings (next: {formatTime(options.next_drain)}, about 2 hours).
          {' '}Jobs that would still be running then wait until after it.
        </p>
      )}
    </>
  );
}
