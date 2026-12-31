import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { AUTH_BASE } from './urls';
import { apiFetch, streamChat } from './api';
import {
  BLOCKED_MESSAGE,
  SESSION_CHECK_INTERVAL_MS,
  _resetSessionForTests,
  blockedMessage,
  classifyApiFailure,
  isSessionEnded,
  noteUserBlocked,
  reportApiFailure,
  shouldCheckSession,
  signInAgainUrl,
  subscribeSession,
} from './session';

// Counts the session checks and answers them with `status`.
function mockMe(status: number | 'network') {
  const calls = { count: 0 };
  server.use(http.get(`${AUTH_BASE}/auth/me`, () => {
    calls.count += 1;
    if (status === 'network') return HttpResponse.error();
    return status === 200 ? HttpResponse.json({ email: 'a@b.c' }) : new HttpResponse(null, { status });
  }));
  return calls;
}

beforeEach(() => _resetSessionForTests());
afterEach(() => vi.useRealTimers());

describe('classifyApiFailure', () => {
  it('reads a fetch TypeError as a network failure', () => {
    expect(classifyApiFailure(new TypeError('Failed to fetch'))).toBe('network');
  });

  it('reads a 401 response as unauthorized', () => {
    expect(classifyApiFailure(new Response(null, { status: 401 }))).toBe('unauthorized');
  });

  it('ignores aborts, other errors and other statuses', () => {
    expect(classifyApiFailure(new DOMException('Aborted', 'AbortError'))).toBeNull();
    expect(classifyApiFailure(new Error('boom'))).toBeNull();
    expect(classifyApiFailure(new Response(null, { status: 403 }))).toBeNull();
    expect(classifyApiFailure(new Response(null, { status: 500 }))).toBeNull();
    expect(classifyApiFailure(new Response('{}', { status: 200 }))).toBeNull();
  });
});

describe('shouldCheckSession', () => {
  const base = { ended: false, checking: false, lastCheckAt: Number.NEGATIVE_INFINITY, now: 100_000 };

  it('checks the first time', () => {
    expect(shouldCheckSession(base)).toBe(true);
  });

  it('waits out the interval after a check', () => {
    expect(shouldCheckSession({ ...base, lastCheckAt: base.now - SESSION_CHECK_INTERVAL_MS + 1 })).toBe(false);
    expect(shouldCheckSession({ ...base, lastCheckAt: base.now - SESSION_CHECK_INTERVAL_MS })).toBe(true);
  });

  it('never checks while a check runs or once the session has ended', () => {
    expect(shouldCheckSession({ ...base, checking: true })).toBe(false);
    expect(shouldCheckSession({ ...base, ended: true })).toBe(false);
  });
});

describe('reportApiFailure', () => {
  it('ends the session when /auth/me answers 401, and tells subscribers', async () => {
    mockMe(401);
    const onChange = vi.fn();
    subscribeSession(onChange);

    reportApiFailure('network');

    await vi.waitFor(() => expect(isSessionEnded()).toBe(true));
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('leaves the session alone when /auth/me still answers', async () => {
    const calls = mockMe(200);
    reportApiFailure('unauthorized');
    await vi.waitFor(() => expect(calls.count).toBe(1));
    await new Promise(r => setTimeout(r, 0));
    expect(isSessionEnded()).toBe(false);
  });

  it('leaves the session alone when /auth/me cannot be reached or fails otherwise', async () => {
    const calls = mockMe('network');
    reportApiFailure('network');
    await vi.waitFor(() => expect(calls.count).toBe(1));
    await new Promise(r => setTimeout(r, 0));
    expect(isSessionEnded()).toBe(false);
  });

  it('does nothing for a failure that says nothing about the session', async () => {
    const calls = mockMe(401);
    reportApiFailure(null);
    await new Promise(r => setTimeout(r, 20));
    expect(calls.count).toBe(0);
    expect(isSessionEnded()).toBe(false);
  });

  it('checks once for a burst of failures, and again only after the interval', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const calls = mockMe(200);

    reportApiFailure('network');
    reportApiFailure('network');
    reportApiFailure('unauthorized');
    await vi.waitFor(() => expect(calls.count).toBe(1));

    vi.setSystemTime(Date.now() + SESSION_CHECK_INTERVAL_MS - 1000);
    reportApiFailure('network');
    await new Promise(r => setTimeout(r, 20));
    expect(calls.count).toBe(1);

    vi.setSystemTime(Date.now() + 1000);
    reportApiFailure('network');
    await vi.waitFor(() => expect(calls.count).toBe(2));
  });
});

describe('signInAgainUrl', () => {
  it('sends the user back to the page they were on', () => {
    expect(signInAgainUrl('https://chat.example.org/c/abc?x=1')).toBe(
      `${AUTH_BASE}/login?redirect=${encodeURIComponent('https://chat.example.org/c/abc?x=1')}`,
    );
  });
});

describe('a blocked user', () => {
  const refusal = { error: { code: 'user_blocked', message: 'Your access has been blocked by an admin.' } };

  it('is known from one refused request, whose body the caller can still read', async () => {
    server.use(http.get('/api/chats', () => HttpResponse.json(refusal, { status: 403 })));
    const onChange = vi.fn();
    subscribeSession(onChange);
    const res = await apiFetch('/api/chats');
    expect(blockedMessage()).toBe(refusal.error.message);
    expect(await res.json()).toEqual(refusal);
    await apiFetch('/api/chats');
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['another 403', { error: { code: 'api_disabled', message: 'Paused.' } }, 403],
    ['the unknown state', { error: { code: 'block_state_unknown', message: 'Try again.' } }, 503],
  ])('is not taken from %s', async (_, body, status) => {
    server.use(http.get('/api/chats', () => HttpResponse.json(body, { status })));
    await apiFetch('/api/chats');
    expect(blockedMessage()).toBeNull();
  });

  it('is not taken from a 403 that is not JSON', async () => {
    server.use(http.get('/api/chats', () => new HttpResponse('<html>', { status: 403 })));
    expect((await apiFetch('/api/chats')).status).toBe(403);
    expect(blockedMessage()).toBeNull();
  });

  it('is read from the form with "detail" and has a text without a message', () => {
    expect(noteUserBlocked({ detail: { error: { code: 'user_blocked' } } })).toBe(true);
    expect(blockedMessage()).toBe(BLOCKED_MESSAGE);
  });

  it.each([[null], ['x'], [{}], [{ error: 'user_blocked' }], [{ detail: 'user_blocked' }]])('ignores %j', (body) => {
    expect(noteUserBlocked(body)).toBe(false);
    expect(blockedMessage()).toBeNull();
  });

  it('hears the refusal in the resume of a cut stream, once and without more attempts', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    let resumes = 0;
    server.use(
      http.post('/api/chat/completions', () => new HttpResponse(
        'event: conversation\ndata: {"id":"c1","stream_id":"s1"}\n\nevent: token\ndata: {"content":"Half"}\n\n',
        { headers: { 'Content-Type': 'text/event-stream' } })),
      http.get('/api/chat/completions/resume', () => { resumes += 1; return HttpResponse.json(refusal, { status: 403 }); }),
    );
    const events: { type: string; data: { message?: string } }[] = [];
    const run = streamChat({ persona: 'munin', messages: [], stream: true } as unknown as Parameters<typeof streamChat>[0],
      e => { events.push(e as never); });
    await vi.waitFor(() => expect(events.some(e => e.type === 'reconnecting')).toBe(true));
    await vi.advanceTimersByTimeAsync(1000);
    await run;
    expect(resumes).toBe(1);
    expect(events.filter(e => e.type === 'error')).toEqual([{ type: 'error', data: { message: refusal.error.message } }]);
  });

  // The live site: the block ends the session, so requests end at the login page
  // and only /auth/me can still say why.
  function shutOut(me: { body?: object; status: number }) {
    server.use(
      http.get(`${AUTH_BASE}/auth/me`, () => HttpResponse.json(me.body ?? {}, { status: me.status })),
      http.get('/api/chat/completions/resume', () => HttpResponse.error()),
      http.get('/api/chats', () => HttpResponse.error()),
    );
  }

  it('is known from /auth/me when requests end at the login page', async () => {
    shutOut({ body: refusal, status: 403 });
    await expect(apiFetch('/api/chats')).rejects.toBeInstanceOf(TypeError);
    await vi.waitFor(() => expect(blockedMessage()).toBe(refusal.error.message));
    expect(isSessionEnded()).toBe(false);
  });

  it.each([
    ['blocked', { body: refusal, status: 403 }, refusal.error.message],
    ['signed out', { status: 401 }, 'Your session has ended.'],
  ])('ends a cut stream after one attempt when %s', async (_, me, message) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    shutOut(me);
    server.use(http.post('/api/chat/completions', () => new HttpResponse(
      'event: conversation\ndata: {"id":"c1","stream_id":"s1"}\n\nevent: token\ndata: {"content":"Half"}\n\n',
      { headers: { 'Content-Type': 'text/event-stream' } })));
    const events: { type: string; data: { message?: string } }[] = [];
    const run = streamChat({ persona: 'munin', messages: [], stream: true } as unknown as Parameters<typeof streamChat>[0],
      e => { events.push(e as never); });
    await vi.waitFor(() => expect(events.some(e => e.type === 'reconnecting')).toBe(true));
    await vi.advanceTimersByTimeAsync(1000);
    await run;
    expect(events.filter(e => e.type === 'reconnecting')).toHaveLength(1);
    expect(events.filter(e => e.type === 'error')).toEqual([{ type: 'error', data: { message } }]);
  });
});
