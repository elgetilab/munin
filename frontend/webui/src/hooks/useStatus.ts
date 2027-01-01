import { useState, useEffect, useRef } from 'react';
import { fetchStatus } from '../lib/api';
import { blockedMessage, isSessionEnded } from '../lib/session';
import type { SystemStatus } from '../lib/types';

export function useStatus(pollInterval = 60000) {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  // A real ref: the previous `{ current: 0 }` object literal was rebuilt on
  // every render and only worked because the effect happened to close over
  // the first one. Any re-run of the effect silently reset the counter, and
  // the 3-strikes-before-offline rule with it.
  const failCountRef = useRef(0);

  useEffect(() => {
    let mounted = true;

    async function check() {
      try {
        const s = await fetchStatus();
        if (mounted) {
          failCountRef.current = 0;
          setStatus(s);
        }
      } catch {
        // Refused, not down. The sleeping page would take the composer away,
        // and with it a draft the notice says can still be copied.
        if (blockedMessage() !== null || isSessionEnded()) return;
        // Only mark offline after 3 consecutive failures.
        // A single 429 or transient error shouldn't trigger sleeping page.
        failCountRef.current += 1;
        if (mounted && failCountRef.current >= 3) {
          setStatus({
            vllm: { status: 'offline', model: '' },
            services: {},
            timestamp: new Date().toISOString(),
          } as SystemStatus);
        }
      }
    }

    check();
    const id = setInterval(check, pollInterval);
    return () => { mounted = false; clearInterval(id); };
  }, [pollInterval]);

  return status;
}
