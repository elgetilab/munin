import type { ReactNode } from 'react';
import { useId } from 'react';
import { CopyButton } from './CopyButton';

// A labelled value with its copy button: label, value and button in one row on
// wider screens, the label above the value on phones. Long values (URLs, model
// ids, keys) wrap only where they must (overflow-wrap: anywhere), so a word
// boundary wins over a mid-token break.

export interface CopyFieldProps {
  /** Visible label, e.g. "Base URL". */
  label: string;
  /** The value shown and copied. */
  value: string;
  /** Accessible name of the copy button. Default: "Copy <label>". */
  copyLabel?: string;
  /** Optional explanation under the value. */
  hint?: ReactNode;
}

export function CopyField({ label, value, copyLabel, hint }: CopyFieldProps) {
  const id = useId();
  return (
    <div
      role="group"
      aria-labelledby={`${id}-label`}
      className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 py-2 sm:grid-cols-[6rem_minmax(0,1fr)_auto]"
    >
      <span id={`${id}-label`} className="col-span-2 text-xs text-text-secondary sm:col-span-1">{label}</span>
      <code className="min-w-0 text-xs bg-bg-primary px-3 py-2 rounded border border-border text-text-primary wrap-anywhere select-all">
        {value}
      </code>
      <CopyButton text={value} label={copyLabel ?? `Copy ${label}`} />
      {hint && <div className="col-span-2 text-xs text-text-secondary sm:col-start-2">{hint}</div>}
    </div>
  );
}
