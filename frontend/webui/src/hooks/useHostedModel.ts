import { useEffect, useState } from 'react';
import { fetchSystemFacts } from '../lib/api';

/** The hosted model as the server names it, or "the hosted model" while it does not. */
export function useHostedModel(): string {
  const [name, setName] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    fetchSystemFacts()
      .then(f => { if (alive) setName(f.fallback?.display || null); })
      .catch(() => { /* the plain words stay */ });
    return () => { alive = false; };
  }, []);
  return name ?? 'the hosted model';
}
