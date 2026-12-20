import { useEffect, useRef, useState } from 'react';
import { copyText } from '../../lib/copyText';

// One copy button for the whole Settings page: the same size and words
// everywhere ("Copy", "Copied", "Copy failed"). It says "Copied" only after the
// browser accepted the text, and a polite live region next to it tells screen
// readers the outcome, because the button's own name stays the same.

export type CopyResult = 'copied' | 'failed';

export interface CopyButtonProps {
  /** The text that goes on the clipboard. */
  text: string;
  /** Accessible name, distinct per instance on a page, e.g. "Copy base URL". */
  label: string;
  /** Extra classes for the button, e.g. layout in a grid. */
  className?: string;
  /** Called after each attempt, e.g. to show a "copy it by hand" hint. */
  onResult?: (result: CopyResult) => void;
}

const RESET_MS = 2000;

export function CopyButton({ text, label, className = '', onResult }: CopyButtonProps) {
  // The outcome remembers which text it was for: new text, new chance, since
  // a stale "Copied" would refer to the old value.
  const [outcome, setOutcome] = useState<{ result: CopyResult; for: string } | null>(null);
  const state = outcome && outcome.for === text ? outcome.result : 'idle';
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const copy = async () => {
    if (timer.current) clearTimeout(timer.current);
    const result: CopyResult = (await copyText(text)) ? 'copied' : 'failed';
    const mine = { result, for: text };
    setOutcome(mine);
    onResult?.(result);
    if (result === 'copied') {
      timer.current = setTimeout(() => setOutcome(o => (o === mine ? null : o)), RESET_MS);
    }
  };

  return (
    <>
      <button
        type="button"
        onClick={copy}
        aria-label={label}
        className={`px-3 py-2 bg-bg-primary border border-border rounded-lg text-xs whitespace-nowrap transition-colors cursor-pointer flex-shrink-0 ${state === 'failed' ? 'text-error' : 'text-text-secondary hover:text-text-primary'} ${className}`}
      >
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : 'Copy'}
      </button>
      <span role="status" className="sr-only">
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : ''}
      </span>
    </>
  );
}
