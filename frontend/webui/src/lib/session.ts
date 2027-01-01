/**
 * Notices a sign-in session that ended while the tab was open.
 *
 * On the live site an expired session makes Caddy answer an /api request with a
 * 302 to the auth service's login page. fetch follows it cross-origin and fails
 * with a TypeError, as a network outage would; some routes answer 401 instead.
 * Neither says for sure that the session is over, so a failure only asks
 * `AUTH_BASE/auth/me`, which answers 401 when it is. That check is throttled, so
 * a burst of failed requests or a server that is down for a while costs one
 * request, not one per failure.
 *
 * Nothing navigates: the page may hold a draft the user has not sent. App shows
 * a notice with a link to sign in again (SessionNotice).
 *
 * The same notice says when an admin has blocked the user. A block also ends the
 * session, so on the live site it looks like the above, and /auth/me answers 403
 * `user_blocked` instead of 401. A request that gets through to the gateway is
 * refused with the same body. Either answer is enough to know. The page shows the
 * notice in place of the errors of each request (ErrorNotice, App).
 *
 * In a host application the login is the host's, and the host's proxy answers once its
 * session is over: with 401 or 403, or with its login page where data was asked for.
 * Any of these asks /auth/me as well, whose answer decides in the same way. Munin does
 * not know the host's login page, so the notice offers to load the page again. There
 * it also takes the place of the errors, and nothing more is sent (App).
 *
 * Somebody else may also have signed in at the host, without opening Munin. Then nothing
 * here fails, it only happens in the other person's name. So the page asks who this is
 * when it is looked at again (watchPerson), and before a change if the last answer is old
 * (samePerson).
 */

import { EMBEDDED } from './base';
import { AUTH_BASE } from './urls';
import { notePerson, personLeft } from './person';
import { PRODUCT } from './product';

/** The least time between two checks of /auth/me. */
export const SESSION_CHECK_INTERVAL_MS = 30_000;

/** The same in a host application after an answer that hardly means anything else. */
export const HOST_CHECK_INTERVAL_MS = 2_000;

/** `host`: an answer that a host application gave in Munin's place. */
export type ApiFailure = 'network' | 'unauthorized' | 'host';

/** What the server says to a blocked user, for a refusal that carries no text. */
export const BLOCKED_MESSAGE = 'Your access has been blocked by an admin.';

/** For a user the host application has not registered. Theirs are the words for its developers. */
export const UNKNOWN_MESSAGE = `You do not have access to ${PRODUCT}. Ask whoever runs this application.`;

let ended = false;
let blocked: string | null = null;
let lastCheckAt = Number.NEGATIVE_INFINITY;
let checking = false;
// When somebody was last looked for without a failure. Apart from lastCheckAt, so that a
// failure right afterwards is still looked into.
let lookedAt = Number.NEGATIVE_INFINITY;
let check: Promise<void> = Promise.resolve();
const listeners = new Set<() => void>();

function setEnded() {
  if (ended) return;
  ended = true;
  listeners.forEach(fn => fn());
}

/** True once /auth/me has said the session is over. */
export function isSessionEnded(): boolean {
  return ended;
}

/** True when every request fails for a reason that SessionNotice gives, so that the
 *  error of each one says nothing more. Munin itself also shows the errors when the
 *  session has ended, as it always did. */
export function accessLost(): boolean {
  return blocked !== null || (EMBEDDED && ended);
}

/** The message once the server has refused this user as blocked, or as one that the host
 *  application has not registered. Otherwise null. */
export function blockedMessage(): string | null {
  return blocked;
}

/**
 * Takes the body of an error (a refused request or a stream's error event) and
 * notes when it says that the user is blocked. Returns whether it does. The
 * gateway sends {"error": ...}; retrieval's own errors have it under "detail".
 */
export function noteUserBlocked(body: unknown): boolean {
  const error = errorIn(body);
  const unknown = EMBEDDED && error?.code === 'unknown_user';
  if (error?.code !== 'user_blocked' && !unknown) return false;
  if (blocked === null) {
    blocked = unknown ? UNKNOWN_MESSAGE : typeof error.message === 'string' && error.message ? error.message : BLOCKED_MESSAGE;
    listeners.forEach(fn => fn());
  }
  return true;
}

function errorIn(body: unknown): { code?: unknown; message?: unknown } | null | undefined {
  const b = body as { error?: unknown; detail?: { error?: unknown } } | null | undefined;
  return (b?.error ?? b?.detail?.error) as ReturnType<typeof errorIn>;
}

/** Takes the body of a 403 (null if it is not JSON): a refusal of this user, one of a single request, or the host's. */
export function noteRefusal(body: unknown): void {
  if (noteUserBlocked(body) || !EMBEDDED) return;
  if (typeof errorIn(body)?.code !== 'string') reportApiFailure('host');
}

/** noteRefusal for a response, whose body stays unread for the caller. */
export async function checkBlocked(res: Response): Promise<void> {
  if (res.status !== 403) return;
  noteRefusal(await res.clone().json().catch(() => null));
}

export function subscribeSession(onChange: () => void): () => void {
  listeners.add(onChange);
  return () => { listeners.delete(onChange); };
}

/** The login page, set to come back to this page afterwards. */
export function signInAgainUrl(href: string = window.location.href): string {
  return `${AUTH_BASE}/login?redirect=${encodeURIComponent(href)}`;
}

/**
 * What a request's outcome says about the session, if anything: a TypeError
 * from fetch (a network failure, which is what a redirect to the login page
 * looks like) or a 401 response. In a host application also a page, or the end of a
 * redirect, where Munin would have sent data. An abort and every other status say nothing.
 */
export function classifyApiFailure(outcome: unknown): ApiFailure | null {
  if (outcome instanceof TypeError) return 'network';
  if (outcome && typeof outcome === 'object' && 'status' in outcome && (outcome as { status: unknown }).status === 401) {
    return 'unauthorized';
  }
  return EMBEDDED && isHostPage(outcome) ? 'host' : null;
}

// Munin sends the files of a chat, which may be pages too, as downloads.
function isHostPage(outcome: unknown): boolean {
  const res = outcome as Partial<Pick<Response, 'redirected'>> & { headers?: Pick<Headers, 'get'> } | null | undefined;
  if (!res || typeof res !== 'object') return false;
  return res.redirected === true
    || (/^text\/html\b/i.test(res.headers?.get('content-type') ?? '') && !res.headers?.get('content-disposition'));
}

/** What classifyApiFailure looks at, of a request that is not a fetch. */
export function xhrAnswer(xhr: XMLHttpRequest) {
  return { status: xhr.status, headers: { get: (name: string) => xhr.getResponseHeader(name) } };
}

/**
 * Whether a failed request should lead to a check of /auth/me now. Pure, so the
 * throttle can be tested on its own.
 */
export function shouldCheckSession(state: { ended: boolean; checking: boolean; lastCheckAt: number; now: number; interval?: number }): boolean {
  if (state.ended || state.checking) return false;
  return state.now - state.lastCheckAt >= (state.interval ?? SESSION_CHECK_INTERVAL_MS);
}

/** Called for every failed API request; checks the session when that is due. */
export function reportApiFailure(failure: ApiFailure | null): void {
  if (!failure) return;
  const now = Date.now();
  const interval = EMBEDDED && failure !== 'network' ? HOST_CHECK_INTERVAL_MS : SESSION_CHECK_INTERVAL_MS;
  if (!shouldCheckSession({ ended, checking, lastCheckAt, now, interval })) return;
  lastCheckAt = now;
  startCheck();
}

function startCheck(): void {
  checking = true;
  check = checkSession().finally(() => { checking = false; });
}

function lookWhoThisIs(maxAgeMs: number): void {
  if (checking || ended || blocked !== null) return;
  if (Date.now() - Math.max(lookedAt, lastCheckAt) < maxAgeMs) return;
  lookedAt = Date.now();
  startCheck();
}

/** In a host application: asks who this is each time the page is looked at again. Called once. */
export function watchPerson(): void {
  if (!EMBEDDED) return;
  const look = () => { if (document.visibilityState === 'visible') lookWhoThisIs(HOST_CHECK_INTERVAL_MS); };
  window.addEventListener('focus', look);
  document.addEventListener('visibilitychange', look);
}

/**
 * In a host application, before a change: false when somebody else is signed in by now. The page is being loaded
 * again then, and nothing may go out.
 */
export async function samePerson(): Promise<boolean> {
  lookWhoThisIs(SESSION_CHECK_INTERVAL_MS);
  await sessionChecked();
  return !personLeft();
}

/**
 * Resolves once a check that is under way has its answer, so that a request that
 * just failed can say why. Not longer than `maxMs`: the auth service may hang too.
 */
export function sessionChecked(maxMs = 3000): Promise<void> {
  if (!checking) return Promise.resolve();
  return Promise.race([check, new Promise<void>(resolve => { setTimeout(resolve, maxMs); })]);
}

/** In a host application: whether this answer means that the session is over. Waits for the check. */
export async function endedBy(res: Response): Promise<boolean> {
  if (!EMBEDDED || (res.status !== 403 && !classifyApiFailure(res))) return false;
  await sessionChecked();
  return ended;
}

/**
 * /auth/me through a host application: who this is, or null. Notes it when the session
 * is over or the user is refused. Null alone means that nobody can say right now.
 */
export async function askHostWhoThisIs(): Promise<{ user?: unknown } | null> {
  // Not followed: the login page may be on another address, which looks like a broken network.
  const res = await fetch(`${AUTH_BASE}/auth/me`, { credentials: 'include', redirect: 'manual' });
  if (res.type === 'opaqueredirect' || res.status === 401) {
    setEnded();
    return null;
  }
  if (res.status === 403) {
    const body = await res.json().catch(() => null);
    if (!noteUserBlocked(body) && typeof errorIn(body)?.code !== 'string') setEnded();
    return null;
  }
  if (!res.ok) return null;
  const text = await res.text();
  try {
    const me = JSON.parse(text);
    if (me && typeof me === 'object' && 'email' in me) {
      lookedAt = Date.now();
      return me;
    }
  } catch { /* a page */ }
  setEnded();
  return null;
}

async function checkSession(): Promise<void> {
  try {
    if (EMBEDDED) {
      const me = await askHostWhoThisIs();
      if (me) notePerson(me.user);
      return;
    }
    const res = await fetch(`${AUTH_BASE}/auth/me`, { credentials: 'include' });
    if (res.status === 401) setEnded();
    else if (res.ok) notePerson((await res.json() as { user?: unknown }).user);
    else await checkBlocked(res);
  } catch {
    // The auth service cannot be reached either, or what answered is not the auth
    // service. Neither says anything about the session.
  }
}

/** Test helper, same pattern as the stores' _reset*ForTests. */
export function _resetSessionForTests(): void {
  ended = false;
  blocked = null;
  lastCheckAt = Number.NEGATIVE_INFINITY;
  lookedAt = Number.NEGATIVE_INFINITY;
  checking = false;
  check = Promise.resolve();
  listeners.clear();
}
