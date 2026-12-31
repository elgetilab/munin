import type { UserBlock } from '../../lib/api';

// With the year: a block can stand for a long time.
function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** "Blocked on 31 Dec 2026, 10:00 by admin@example.org". */
export function blockedLine(block: UserBlock): string {
  return `Blocked${block.at ? ` on ${formatWhen(block.at)}` : ''}${block.by ? ` by ${block.by}` : ''}`;
}
