/**
 * The composer's text across a reload after the session of a host application has
 * ended (SessionNotice). It waits in this tab, past the host's login, and only for the
 * person who wrote it. Attachments are not kept.
 */

/** Also named in lib/person.ts, which deletes it when somebody else signs in. */
export const UNSENT_TEXT_KEY = 'munin_unsent_text';

let typed = '';

/** What is in the composer now. */
export function noteTyped(text: string): void {
  typed = text;
}

/** Keeps the composer's text for `user`. Call just before the page is loaded again. */
export function keepUnsentText(user: string | undefined): void {
  try {
    if (user && typed.trim()) sessionStorage.setItem(UNSENT_TEXT_KEY, JSON.stringify({ user, text: typed }));
  } catch { /* no storage, or full: the text is lost, as with any reload */ }
}

/** What `user` has left, once. Anybody else's is deleted unseen. */
export function takeUnsentText(user: string | undefined): string | null {
  try {
    const kept = JSON.parse(sessionStorage.getItem(UNSENT_TEXT_KEY) ?? 'null');
    sessionStorage.removeItem(UNSENT_TEXT_KEY);
    return kept && user && kept.user === user && typeof kept.text === 'string' ? kept.text : null;
  } catch {
    return null;
  }
}
