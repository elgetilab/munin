// The Jobs page wired into the shell: its paths, the Sidebar entry, Back and
// Forward, and the admin dashboard's Jobs tab.

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import App from '../../App';
import { AdminPanel } from '../AdminPanel';
import { _resetChatStoreForTests } from '../../stores/chatStore';
import { _resetUiStoreForTests, useUiStore } from '../../stores/uiStore';
import { _resetUserStoreForTests } from '../../stores/userStore';
import { _resetWorkspaceStoreForTests } from '../../stores/workspaceStore';
import { _resetSessionForTests } from '../../lib/session';
import { _resetJobsAvailabilityForTests } from './jobsHooks';

function openAt(path: string) {
  window.history.replaceState(null, '', path);
  return render(<App />);
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {},
  }));
  _resetChatStoreForTests();
  _resetUiStoreForTests();
  _resetUserStoreForTests();
  _resetWorkspaceStoreForTests();
  _resetSessionForTests();
  _resetJobsAvailabilityForTests();
  useUiStore.setState({ sidebarOpen: true });
  server.use(http.get('/api/tags', () => new HttpResponse(null, { status: 500 })));
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, '', '/');
  _resetJobsAvailabilityForTests();
});

describe('Jobs in the shell', () => {
  it('opens /compute/<id> directly and keeps the address', async () => {
    openAt('/compute/j00000000000d');
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe('j00000000000d'));
    expect(await screen.findByRole('heading', { name: 'finished fit' })).toBeInTheDocument();
    expect(screen.getByText('Compute', { selector: '[aria-current="page"]' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/compute/j00000000000d');
  });

  it('turns the plan\'s /#jobs into /compute', async () => {
    openAt('/#jobs');
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe(true));
    expect(window.location.pathname).toBe('/compute');
    expect(window.location.hash).toBe('');
  });

  it('rewrites an old /jobs/<id> link to /compute/<id>', async () => {
    openAt('/jobs/j00000000000d');
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe('j00000000000d'));
    expect(window.location.pathname).toBe('/compute/j00000000000d');
  });

  it('has a Compute entry in the sidebar that opens the page, and Chat goes back', async () => {
    const user = userEvent.setup();
    openAt('/');
    const entry = await screen.findByRole('link', { name: 'Compute' });
    expect(entry).toHaveAttribute('href', '/compute');
    await user.click(entry);
    expect(window.location.pathname).toBe('/compute');
    expect(await screen.findByRole('heading', { name: 'Compute' })).toBeInTheDocument();
    await user.click(screen.getByRole('link', { name: 'Chat' }));
    expect(useUiStore.getState().showJobsPage).toBe(false);
    expect(window.location.pathname).toBe('/');
  });

  it('hides the entry for someone jobs are not open to', async () => {
    server.use(http.get('/api/jobs/options', () => HttpResponse.json(
      { detail: { error: { code: 'jobs_disabled', message: 'no' } } }, { status: 403 },
    )));
    openAt('/');
    await screen.findByRole('link', { name: 'New chat' });
    await act(async () => { await new Promise(r => setTimeout(r, 20)); });
    expect(screen.queryByRole('link', { name: 'Compute' })).not.toBeInTheDocument();
  });

  it('follows Back from a job to the list', async () => {
    openAt('/compute');
    await screen.findByRole('heading', { name: 'Compute' });
    window.history.pushState(null, '', '/compute/j00000000000c');
    act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe('j00000000000c'));
    window.history.replaceState(null, '', '/compute');
    act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe(true));
    window.history.replaceState(null, '', '/');
    act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
    await waitFor(() => expect(useUiStore.getState().showJobsPage).toBe(false));
  });
});

describe('Admin dashboard', () => {
  it('has a Compute tab after Review', async () => {
    const user = userEvent.setup();
    render(<AdminPanel />);
    const tabs = screen.getAllByRole('button').map(b => b.textContent);
    expect(tabs.indexOf('Compute')).toBe(tabs.indexOf('Review') + 1);
    await user.click(screen.getByRole('button', { name: 'Compute' }));
    expect(await screen.findByText('CPUs in use')).toBeInTheDocument();
  });

  it('opens on the Compute tab from ?admin=jobs', async () => {
    useUiStore.getState().setAdminLink({ tab: 'jobs', week: null });
    render(<AdminPanel />);
    expect(await screen.findByText('Limits per user')).toBeInTheDocument();
  });
});
