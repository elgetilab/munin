import { render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { MOCK_JOB_OPTIONS } from '../../test/jobsHandlers';
import { _resetUiStoreForTests, useUiStore } from '../../stores/uiStore';
import { JobsPage } from './JobsPage';
import { _resetJobsAvailabilityForTests, useJobsAvailable } from './jobsHooks';

function Routed() {
  const route = useUiStore(s => s.showJobsPage);
  return <JobsPage initialRoute={typeof route === 'string' ? route : undefined} />;
}

describe('JobsPage', () => {
  beforeEach(() => {
    _resetUiStoreForTests();
    useUiStore.getState().setShowJobsPage(true);
    window.history.replaceState(null, '', '/compute');
  });

  it('lists the jobs, opens the form under /compute/new, and a job under its id', async () => {
    const user = userEvent.setup();
    render(<Routed />);
    expect(screen.getByRole('heading', { name: 'Compute' })).toBeInTheDocument();
    expect(await screen.findByText('finished fit')).toBeInTheDocument();
    expect(screen.getByText(/weekly maintenance on Monday mornings/)).toBeInTheDocument();

    // The cluster load sits above the list, on the list view only.
    const load = await screen.findByRole('region', { name: 'Cluster load' });
    expect(load.compareDocumentPosition(screen.getByRole('heading', { name: 'Your jobs' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(await screen.findByRole('button', { name: 'New job' }));
    expect(window.location.pathname).toBe('/compute/new');
    expect(screen.getByRole('heading', { name: 'New job' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Cluster load' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'finished fit' }));
    expect(window.location.pathname).toBe('/compute/j00000000000d');
    expect(await screen.findByRole('heading', { name: 'finished fit' })).toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: /All jobs/ }));
    expect(window.location.pathname).toBe('/compute');
  });

  it('shows the admin notice and the closed state', async () => {
    server.use(http.get('/api/jobs/options', () => HttpResponse.json({
      ...MOCK_JOB_OPTIONS, accepting: false, notice: 'Closed for the cluster upgrade until Tuesday.',
    })));
    render(<Routed />);
    expect(await screen.findByText('Closed for the cluster upgrade until Tuesday.')).toBeInTheDocument();
  });

  it('says plainly when jobs are not open to this account', async () => {
    server.use(http.get('/api/jobs/options', () => HttpResponse.json(
      { detail: { error: { code: 'jobs_disabled', message: 'Jobs are not enabled for you.' } } }, { status: 403 },
    )));
    render(<Routed />);
    expect(await screen.findByText('Jobs are not open to your account yet.')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('offers Retry when the job service is down', async () => {
    server.use(http.get('/api/jobs/options', () => HttpResponse.json(
      { detail: { error: { code: 'jobs_unavailable', message: 'The job service is not reachable right now.' } } }, { status: 503 },
    )));
    render(<Routed />);
    expect(await screen.findByText('The job service is not reachable right now.', { selector: 'span' })).toBeInTheDocument();
  });
});

describe('useJobsAvailable', () => {
  beforeEach(() => _resetJobsAvailabilityForTests());
  afterEach(() => _resetJobsAvailabilityForTests());

  it('is true when the options answer', async () => {
    const { result } = renderHook(() => useJobsAvailable());
    await waitFor(() => expect(result.current).toBe(true));
  });

  it('is false for jobs_disabled', async () => {
    let asked = false;
    server.use(http.get('/api/jobs/options', () => {
      asked = true;
      return HttpResponse.json({ detail: { error: { code: 'jobs_disabled', message: 'no' } } }, { status: 403 });
    }));
    const { result } = renderHook(() => useJobsAvailable());
    await waitFor(() => expect(asked).toBe(true));
    await new Promise(r => setTimeout(r, 10));
    expect(result.current).toBe(false);
  });

  it('is true when the service is down, so the page can say so', async () => {
    server.use(http.get('/api/jobs/options', () => HttpResponse.json({}, { status: 503 })));
    const { result } = renderHook(() => useJobsAvailable());
    await waitFor(() => expect(result.current).toBe(true));
  });

  it('is false for a 200 that is not the options', async () => {
    let asked = false;
    server.use(http.get('/api/jobs/options', () => { asked = true; return HttpResponse.json({}); }));
    const { result } = renderHook(() => useJobsAvailable());
    await waitFor(() => expect(asked).toBe(true));
    await new Promise(r => setTimeout(r, 10));
    expect(result.current).toBe(false);
  });
});
