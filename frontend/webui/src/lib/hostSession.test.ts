import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { server } from '../test/msw-server';
import { underHost } from '../test/underHost';
import { classifyApiFailure, noteRefusal, noteUserBlocked } from './session';

// The end of a session and a refusal as part of a host application. session.test.ts has Munin itself.

const ME = { email: '', name: 'A Person', user: 'h-a' };
const page = (status = 200) => new HttpResponse('<h1>Login</h1>', { status, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
const refusal = (code: string) => HttpResponse.json({ error: { code, message: 'words of the server' } }, { status: 403 });

function me(answer: () => Response | Promise<Response>) {
  let asked = 0;
  server.use(http.get('/munin/auth/me', () => { asked += 1; return answer(); }));
  return () => asked;
}

afterEach(() => vi.restoreAllMocks());

describe('/auth/me through a host application', () => {
  const cases: [string, () => Response, string][] = [
    ['401', () => HttpResponse.json({ error: { code: 'host_required' } }, { status: 401 }), 'ended'],
    ['403 of the host', () => page(403), 'ended'],
    ['403 with JSON of the host', () => HttpResponse.json({ error: 'Forbidden' }, { status: 403 }), 'ended'],
    ['a login page', () => page(), 'ended'],
    ['JSON of something else', () => HttpResponse.json({ ok: true }), 'ended'],
    ['blocked', () => refusal('user_blocked'), 'words of the server'],
    ['unknown', () => refusal('unknown_user'), 'You do not have access to Munin. Ask whoever runs this application.'],
    ['another refusal by Munin', () => refusal('wrong_origin'), 'nothing'],
    ['503', () => page(503), 'nothing'],
    ['who it is', () => HttpResponse.json(ME), 'nothing'],
  ];
  it.each(cases)('%s', async (_name, answer, verdict) => {
    await underHost(async () => {
      me(answer);
      const s = await import('./session');
      const who = await s.askHostWhoThisIs();
      expect(who).toEqual(_name === 'who it is' ? ME : null);
      expect(s.blockedMessage() ?? (s.isSessionEnded() ? 'ended' : 'nothing')).toBe(verdict);
      expect(s.accessLost()).toBe(verdict !== 'nothing');
    });
  });

  it('is not followed to the login page', async () => {
    await underHost(async () => {
      const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue({ type: 'opaqueredirect', status: 0, ok: false } as Response);
      const s = await import('./session');
      await s.askHostWhoThisIs();
      expect(fetch.mock.calls[0][1]).toMatchObject({ redirect: 'manual' });
      expect(s.isSessionEnded()).toBe(true);
    });
  });
});

describe('an answer that the host gave in Munin\'s place', () => {
  const html = { status: 200, headers: new Headers({ 'content-type': 'text/html' }) };
  const file = { status: 200, headers: new Headers({ 'content-type': 'text/html', 'content-disposition': 'attachment' }) };
  it('is noticed there, and means nothing in Munin itself', async () => {
    expect(classifyApiFailure(html)).toBeNull();
    expect(classifyApiFailure({ status: 200, redirected: true })).toBeNull();
    expect(noteUserBlocked({ error: { code: 'unknown_user' } })).toBe(false);
    await underHost(async () => {
      const s = await import('./session');
      expect(s.classifyApiFailure(html)).toBe('host');
      expect(s.classifyApiFailure({ status: 200, redirected: true })).toBe('host');
      expect(s.classifyApiFailure(file)).toBeNull();
      expect(s.classifyApiFailure({ status: 404, headers: new Headers({ 'content-type': 'application/json' }) })).toBeNull();
    });
  });

  it('asks who this is, at most every two seconds, and one later end is still seen', async () => {
    await underHost(async () => {
      const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
      let answer = () => HttpResponse.json(ME) as Response;
      const asked = me(() => answer());
      const s = await import('./session');
      s.noteRefusal(null);
      await s.sessionChecked();
      s.noteRefusal(null);
      await s.sessionChecked();
      expect(asked()).toBe(1);
      expect(s.isSessionEnded()).toBe(false);
      // A refusal in Munin's own words is not the host's.
      now.mockReturnValue(1_010_000);
      s.noteRefusal({ detail: { error: { code: 'jobs_disabled' } } });
      await s.sessionChecked();
      expect(asked()).toBe(1);
      answer = () => page();
      s.noteRefusal(null);
      await s.sessionChecked();
      expect(s.isSessionEnded()).toBe(true);
    });
  });

  it('is never looked for in Munin itself', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch');
    noteRefusal(null);
    noteRefusal({ error: 'Forbidden' });
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe('a message sent after the end', () => {
  it.each([['a login page', () => page()], ['403 of the host', () => page(403)], ['401', () => page(401)]])('comes back with a reason: %s', async (_name, answer) => {
    await underHost(async () => {
      me(answer);
      server.use(http.post('/munin/api/chat/completions', answer));
      const { streamChat } = await import('./api');
      const events: unknown[] = [];
      await streamChat({ messages: [{ role: 'user', content: 'x' }] } as never, e => events.push(e), undefined as never);
      expect(events).toEqual([{ type: 'error', data: { message: 'Your session has ended.', code: 'session_ended' } }]);
    });
  });
});

describe('somebody else signs in at the host while this page is open', () => {
  async function openPage() {
    const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    let user = 'h-a';
    const asked = me(() => HttpResponse.json({ ...ME, user }));
    const sent: string[] = [];
    server.use(http.post('/munin/api/:what', ({ params }) => { sent.push(String(params.what)); return HttpResponse.json({}); }));
    const [session, api, person] = [await import('./session'), await import('./api'), await import('./person')];
    const left = vi.fn();
    person.onOtherPerson(change => left(change));
    await api.fetchMe();
    return { now, asked, sent, session, api, left, become: (who: string) => { user = who; } };
  }

  it('a change is not sent in their name, and the page starts again', async () => {
    await underHost(async () => {
      const p = await openPage();
      await p.api.apiFetch('/munin/api/one', { method: 'POST' });
      expect(p.asked()).toBe(1);      // the answer is fresh
      p.become('h-b');
      p.now.mockReturnValue(1_031_000);
      await expect(p.api.apiFetch('/munin/api/two', { method: 'POST' })).rejects.toMatchObject({ name: 'AbortError' });
      await expect(p.api.uploadDocument(new File(['x'], 'x.txt'))).rejects.toMatchObject({ name: 'AbortError' });
      expect(p.sent).toEqual(['one']);
      expect(p.left).toHaveBeenCalledWith({ notesAreOld: true, atStart: false });
    });
  });

  it('the page asks when it is looked at again, and a change waits for the answer', async () => {
    await underHost(async () => {
      const p = await openPage();
      p.session.watchPerson();
      window.dispatchEvent(new Event('focus'));
      expect(p.asked()).toBe(1);
      p.become('h-b');
      p.now.mockReturnValue(1_003_000);
      window.dispatchEvent(new Event('focus'));
      document.dispatchEvent(new Event('visibilitychange'));
      await expect(p.api.apiFetch('/munin/api/two', { method: 'POST' })).rejects.toMatchObject({ name: 'AbortError' });
      expect(p.asked()).toBe(2);
      expect(p.sent).toEqual([]);
    });
  });

  it('an answer that does not come holds nothing back', async () => {
    await underHost(async () => {
      const p = await openPage();
      me(() => page(503));
      p.now.mockReturnValue(1_031_000);
      await p.api.apiFetch('/munin/api/one', { method: 'POST' });
      expect(p.sent).toEqual(['one']);
    });
  });
});

describe('the text that was not sent', () => {
  it('is for the same person, once', async () => {
    const { keepUnsentText, noteTyped, takeUnsentText } = await import('./unsentText');
    noteTyped('  ');
    keepUnsentText('h-a');
    expect(sessionStorage.length).toBe(0);
    noteTyped('words');
    keepUnsentText(undefined);
    expect(sessionStorage.length).toBe(0);
    keepUnsentText('h-a');
    expect(takeUnsentText('h-a')).toBe('words');
    expect(takeUnsentText('h-a')).toBeNull();
    keepUnsentText('h-a');
    expect(takeUnsentText('h-b')).toBeNull();
    expect(sessionStorage.length).toBe(0);
  });
});
