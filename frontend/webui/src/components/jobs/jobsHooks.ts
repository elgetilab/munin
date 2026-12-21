// Hooks the Jobs page, the admin Jobs tab and the nav share: polling that
// rests while the page is hidden, a ticking clock, and whether the Jobs entry
// shows.

import { useEffect, useRef, useState } from 'react';
import { fetchJobOptions, JobsApiError } from '../../lib/jobsApi';

function pageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

/**
 * Calls `tick` every `ms` milliseconds while the page is visible; null stops
 * it. Coming back to a hidden tab calls it at once. The latest `tick` is used,
 * so the caller need not memoise it.
 */
export function usePolling(tick: () => void, ms: number | null): void {
  const latest = useRef(tick);
  useEffect(() => { latest.current = tick; });
  useEffect(() => {
    if (ms === null) return;
    let timer: ReturnType<typeof setInterval> | undefined;
    const start = () => {
      clearInterval(timer);
      timer = pageVisible() ? setInterval(() => latest.current(), ms) : undefined;
    };
    const onVisibility = () => {
      if (pageVisible()) latest.current();
      start();
    };
    start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [ms]);
}

/** Re-renders every `ms` while `on`, for a runtime that counts up. */
export function useNow(on: boolean, ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  usePolling(() => setNow(Date.now()), on ? ms : null);
  return now;
}

// ── Whether the Jobs entry shows ─────────────────────────────────────────────
//
// GET /api/jobs/options answers 200 for someone who may use jobs and 403
// jobs_disabled for someone who may not. Other errors (the broker down) still
// show the entry, so the page can say what is wrong. A 200 that is not the
// options shape (an old backend, a catch-all mock) hides it. Asked once a load.

type Availability = 'unknown' | 'available' | 'hidden';

let availability: Availability = 'unknown';
let pending: Promise<Availability> | null = null;
const listeners = new Set<(a: Availability) => void>();

export function loadJobsAvailability(): Promise<Availability> {
  if (!pending) {
    pending = fetchJobOptions()
      .then((o): Availability => (o && Array.isArray(o.images) ? 'available' : 'hidden'))
      .catch((e): Availability => (e instanceof JobsApiError && (e.status === 403 || e.status === 401) ? 'hidden' : 'available'))
      .then(a => {
        availability = a;
        listeners.forEach(l => l(a));
        return a;
      });
  }
  return pending;
}

export function useJobsAvailable(): boolean {
  const [a, setA] = useState<Availability>(availability);
  useEffect(() => {
    listeners.add(setA);
    void loadJobsAvailability().then(setA);
    return () => { listeners.delete(setA); };
  }, []);
  return a === 'available';
}

export function _resetJobsAvailabilityForTests(): void {
  availability = 'unknown';
  pending = null;
}
