import type { UserBlock } from '../../lib/api';
import { blockedLine } from './blockText';

/** Beside the name, the column a phone shows without panning. */
export function BlockedMark({ block }: { block?: UserBlock }) {
  if (!block?.blocked) return null;
  return (
    <span
      title={[blockedLine(block), block.reason].filter(Boolean).join('. ')}
      className="inline-block text-[10px] font-medium uppercase tracking-wide px-1.5 py-0.5 rounded border border-error/50 text-error"
    >
      Blocked
    </span>
  );
}
