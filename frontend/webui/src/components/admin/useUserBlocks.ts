import { useCallback, useEffect, useState } from 'react';
import { fetchUserBlocks } from '../../lib/api';
import type { UserBlock, UserBlockResult } from '../../lib/api';

/** Who is blocked, by user key; null until it is known. Read again when `reloadKey` changes. */
export function useUserBlocks(reloadKey: number) {
  const [blocks, setBlocks] = useState<Record<string, UserBlock> | null>(null);
  const [blocksError, setBlocksError] = useState<string | null>(null);
  const [blocksReloadKey, setBlocksReloadKey] = useState(0);
  const reloadBlocks = useCallback(() => setBlocksReloadKey(k => k + 1), []);
  useEffect(() => {
    let cancelled = false;
    fetchUserBlocks()
      .then(b => { if (!cancelled) { setBlocks(b); setBlocksError(null); } })
      .catch(e => { if (!cancelled) setBlocksError(e instanceof Error ? e.message : 'Failed to load'); });
    return () => { cancelled = true; };
  }, [reloadKey, blocksReloadKey]);
  // The answer to a change counts at once. The new read also drops an older one
  // still on its way, which would bring the old state back.
  const blockChanged = (r: UserBlockResult) => {
    setBlocks(prev => {
      const next = { ...prev };
      if (r.blocked) next[r.user_key] = r;
      else delete next[r.user_key];
      return next;
    });
    reloadBlocks();
  };
  return { blocks, blocksError, reloadBlocks, blockChanged };
}
