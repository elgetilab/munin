import { act, render, renderHook, screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { useStatus } from '../hooks/useStatus';
import { uploadDocument } from '../lib/api';
import { uploadJobFile } from '../lib/jobsApi';
import { _resetSessionForTests, blockedMessage, isSessionEnded, noteUserBlocked, reportApiFailure } from '../lib/session';
import { AUTH_BASE } from '../lib/urls';
import { SessionNotice } from './SessionNotice';
import { ErrorNotice } from './ui/ErrorNotice';

const REFUSAL = { error: { code: 'user_blocked', message: 'Your access has been blocked by an admin.' } };

beforeEach(() => _resetSessionForTests());
afterEach(() => { act(() => _resetSessionForTests()); vi.useRealTimers(); });

describe('SessionNotice for a blocked user', () => {
  it('takes the place of every error, and offers no sign-in', () => {
    render(<><ErrorNotice message="Failed to fetch chats" /><ErrorNotice message="Failed to fetch projects" /><SessionNotice /></>);
    expect(screen.getAllByRole('alert')).toHaveLength(2);
    act(() => { noteUserBlocked(REFUSAL); });
    expect(screen.getByRole('alert')).toHaveTextContent('Your access has been blocked by an admin. You can still copy');
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('stays when the session ends as well', async () => {
    server.use(http.get(`${AUTH_BASE}/auth/me`, () => new HttpResponse(null, { status: 401 })));
    render(<SessionNotice />);
    await act(async () => {
      noteUserBlocked(REFUSAL);
      reportApiFailure('unauthorized');
      await vi.waitFor(() => expect(isSessionEnded()).toBe(true));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('blocked by an admin');
    expect(screen.queryByText(/session has ended/)).not.toBeInTheDocument();
  });
});

describe('SessionNotice at the end of a session in Munin itself', () => {
  it('offers the login page, and the errors of the requests stay beside it', async () => {
    server.use(http.get(`${AUTH_BASE}/auth/me`, () => new HttpResponse(null, { status: 401 })));
    render(<><ErrorNotice message="Failed to fetch chats" /><SessionNotice /></>);
    await act(async () => {
      reportApiFailure('unauthorized');
      await vi.waitFor(() => expect(isSessionEnded()).toBe(true));
    });
    expect(screen.getByRole('link', { name: 'Sign in again' })).toHaveAttribute('href', expect.stringContaining('/login?redirect='));
    expect(screen.queryByRole('button', { name: 'Reload' })).not.toBeInTheDocument();
    expect(screen.getByText('Failed to fetch chats')).toBeInTheDocument();
  });
});

describe('the uploads, which do not use fetch', () => {
  it('notice a block in a document upload', async () => {
    server.use(http.post('/api/documents/upload', () => HttpResponse.json(REFUSAL, { status: 403 })));
    await expect(uploadDocument(new File(['x'], 'a.txt'))).rejects.toThrow(REFUSAL.error.message);
    expect(blockedMessage()).toBe(REFUSAL.error.message);
  });

  it('notice a block in a job upload', async () => {
    server.use(http.put('/api/jobs/:id/files/*', () => HttpResponse.json(REFUSAL, { status: 403 })));
    await expect(uploadJobFile('j1', 'in/a.txt', new Blob(['x']))).rejects.toThrow(REFUSAL.error.message);
    expect(blockedMessage()).toBe(REFUSAL.error.message);
  });
});

describe('useStatus', () => {
  // Three failed checks mean "offline", and the page for that has no composer.
  it.each([['down', false], ['refused as blocked', true]])('when the server is %s', async (_, blocked) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let calls = 0;
    server.use(http.get('/api/status', () => {
      calls += 1;
      return blocked ? HttpResponse.json(REFUSAL, { status: 403 }) : new HttpResponse(null, { status: 503 });
    }));
    const { result, unmount } = renderHook(() => useStatus(1000));
    for (let n = 1; n <= 4; n++) {
      await act(async () => {
        await vi.waitFor(() => expect(calls).toBe(n));
        await new Promise(r => setTimeout(r, 20));
        vi.advanceTimersByTime(1000);
      });
    }
    expect(result.current?.vllm.status).toBe(blocked ? undefined : 'offline');
    unmount();
  });
});
