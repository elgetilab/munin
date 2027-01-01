/**
 * Whose notes this browser keeps. A few of them lie in the browser's storage without
 * a name on them: which answer was still running, the chats reported, whether the
 * next chat is a temporary one. When /auth/me names somebody other than last time,
 * they are deleted, and nothing of the other person stays in the page.
 *
 * Every answer of /auth/me comes through notePerson, also the ones a tab that has
 * been open for a while gets. Such a tab rarely asks, and nothing it does fails with
 * the new person's cookie, so it also watches the name another tab writes, and in a
 * host application it asks when it is looked at again (lib/session.ts). Stores are not
 * named here, they import the code that calls this: stores/forgetPerson.ts says what
 * happens to the page.
 */

import { UNSENT_TEXT_KEY } from './unsentText';

/** The account key ("u12") the notes belong to. */
export const LAST_PERSON_KEY = 'munin_last_user';

// Only Munin's own keys, each by name: a host application's are on the same address.
// Theme, window layout ("munin-ui") and the install hint belong to the browser.
const LOCAL_KEYS = ['munin.active_stream', 'munin-workspace', 'munin_reported_chats', 'munin_starred_chats'];
const SESSION_KEYS = ['munin_session_started', UNSENT_TEXT_KEY];

export interface PersonChange {
  /** False when another tab has put this browser's notes right already. */
  notesAreOld: boolean;
  /** True when this page has shown nothing of anybody yet but what was stored. */
  atStart: boolean;
}

type Handler = (change: PersonChange, deleteNotes: () => void) => void;

let handler: Handler = (_change, deleteNotes) => deleteNotes();
let current: string | null = null;
let left = false;
// Whose notes the stores read as the page started. Another tab may have put the
// browser's right since, but not what this page has in memory.
let startedWith = lastPerson();

/** Says what to do with the page. Called once, before the page is drawn. */
export function onOtherPerson(next: Handler): void {
  handler = next;
}

/** True once this page, which showed somebody's things, belongs to nobody and is being
 *  loaded again. What it still sends would go out as the new person. */
export function personLeft(): boolean {
  return left;
}

// Another tab knows by now that somebody else is signed in. It has put the notes
// right, so they are not deleted again.
function lookAgain(): void {
  const before = current ?? startedWith;
  const last = lastPerson();
  if (before === null || last === null || last === before) return;
  const atStart = current === null;
  if (atStart) startedWith = last;
  else {
    current = last;
    left = true;
  }
  handler({ notesAreOld: false, atStart }, () => {
    if (!atStart) deleteKeys(() => sessionStorage, SESSION_KEYS);
  });
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', e => { if (e.key === LAST_PERSON_KEY) lookAgain(); });
  // A page the browser kept for Back was told nothing meanwhile.
  window.addEventListener('pageshow', e => { if (e.persisted) lookAgain(); });
}

function lastPerson(): string | null {
  try {
    return localStorage.getItem(LAST_PERSON_KEY);
  } catch {
    return null;
  }
}

// A name that cannot be written must not stay the old one: every load would then
// find somebody else and start again.
function remember(user: string): void {
  try {
    localStorage.setItem(LAST_PERSON_KEY, user);
  } catch {
    try { localStorage.removeItem(LAST_PERSON_KEY); } catch { /* no storage, no notes */ }
  }
}

function deleteKeys(storage: () => Storage, keys: string[]): void {
  try {
    for (const key of keys) storage().removeItem(key);
  } catch { /* no storage, no notes */ }
}

/** Takes the `user` of an answer of /auth/me. Without one nothing is known, and nothing happens. */
export function notePerson(user: unknown): void {
  if (typeof user !== 'string' || !user) return;
  const before = current ?? startedWith;
  const atStart = current === null;
  const last = lastPerson();
  current = user;
  if (last !== user) remember(user);
  const notesAreOld = last !== null && last !== user;
  const pageIsOld = before !== null && before !== user;
  if (!notesAreOld && !pageIsOld) return;
  if (!atStart) left = true;
  handler({ notesAreOld, atStart }, () => {
    if (notesAreOld) deleteKeys(() => localStorage, LOCAL_KEYS);
    // At the start this page has just set it itself (App.tsx).
    if (!atStart) deleteKeys(() => sessionStorage, SESSION_KEYS);
  });
}

export function _resetPersonForTests(): void {
  current = null;
  left = false;
  startedWith = lastPerson();
  handler = (_change, deleteNotes) => deleteNotes();
}
