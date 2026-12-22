// Pieces the Jobs page and the admin Jobs tab share: class names in the
// Settings style and the state badge.

import { STATE_LABELS, stateTone } from '../../lib/jobsFormat';
import type { JobState } from '../../lib/jobsTypes';

export const CARD = 'bg-bg-secondary border border-border rounded-xl';
export const LABEL = 'block text-sm text-text-secondary mb-1';
export const HINT = 'text-xs text-text-secondary mt-1';
export const FIELD_ERROR = 'text-xs text-error mt-1';
export const INPUT = 'w-full px-3 py-1.5 bg-bg-tertiary border border-border rounded-lg text-sm text-text-primary placeholder-text-secondary outline-none focus:border-text-secondary transition-colors disabled:opacity-50';
export const INPUT_INVALID = 'border-error focus:border-error';
export const PRIMARY = 'px-4 py-1.5 max-md:min-h-11 bg-accent text-bg-primary rounded-lg text-sm font-medium hover:bg-accent-hover transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed';
export const SECONDARY = 'px-3 py-1.5 bg-bg-tertiary border border-border rounded-lg text-sm text-text-primary hover:border-text-secondary transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed no-underline inline-flex items-center';
export const DANGER = 'px-3 py-1.5 border border-error rounded-lg text-sm text-error hover:bg-error/10 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed';
export const LINK_BUTTON = 'text-sm text-accent hover:underline cursor-pointer';
export const NOTE = 'px-4 py-3 rounded-lg text-sm border';
export const NOTE_INFO = `${NOTE} bg-accent/10 border-accent/40 text-text-primary`;
export const NOTE_WARN = `${NOTE} bg-warning/10 border-warning text-text-primary`;

export function StateBadge({ state }: { state: JobState }) {
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium whitespace-nowrap ${stateTone(state)}`}>
      {STATE_LABELS[state] ?? state}
    </span>
  );
}

/** Sleipnir, the node Compute runs on, for the Compute entry. Decorative;
 *  a mask so it takes the text colour in light and dark (like the raven in
 *  ModeChip). */
export function JobsIcon({ size = 16, className }: { size?: number; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block bg-current [mask:url(/shared/sleipnir_logo.svg)_center/contain_no-repeat] ${className ?? ''}`}
      style={{ width: size, height: size }}
    />
  );
}

/** Sleipnir under the moon, beside the Compute page title. Decorative. */
export function ComputeMark({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block bg-current [mask:url(/shared/sleipnir_logo_moon.svg)_center_bottom/contain_no-repeat] ${className ?? ''}`}
    />
  );
}
