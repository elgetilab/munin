// Deep link into the admin dashboard: ?admin=<tab>[&week=YYYY-Www].
//
// The weekly review e-mail links to /?admin=review&week=2026-W50. The query is
// read once on load and removed from the address bar (keeping the path, any
// other parameters and the history state), so a reload or a shared URL does not
// reopen the dashboard. Whether the dashboard then opens is up to the caller:
// only an admin gets it.

import { appLocation, replaceUrl } from './base';

export interface AdminDeepLink {
  tab: string;
  week: string | null;
}

const TAB_RE = /^[a-z]{1,20}$/;
const WEEK_RE = /^\d{4}-W\d{2}$/;

export function takeAdminDeepLink(): AdminDeepLink | null {
  if (typeof window === 'undefined') return null;
  const { pathname, search, hash } = appLocation();
  const params = new URLSearchParams(search);
  const tab = params.get('admin');
  if (tab === null) return null;
  const week = params.get('week');
  params.delete('admin');
  params.delete('week');
  const rest = params.toString();
  replaceUrl(window.history.state, pathname + (rest ? `?${rest}` : '') + hash);
  if (!TAB_RE.test(tab)) return null;
  return { tab, week: week && WEEK_RE.test(week) ? week : null };
}
