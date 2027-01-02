import { useId } from 'react';
import { PRODUCT } from '../lib/product';

export interface OwnModelSwitchProps {
  on: boolean;
  keyName: string;
  hostedModel: string;
  disabled?: boolean;
  onChange: (on: boolean) => void;
}

/** The switch of one API key: refuse its requests rather than let a hosted model answer. */
export function OwnModelSwitch({ on, keyName, hostedModel, disabled, onChange }: OwnModelSwitchProps) {
  const id = useId();
  return (
    <div className="flex items-start gap-3 mt-2">
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={`Only ${PRODUCT}'s own model for ${keyName}`}
        aria-describedby={`${id}-what`}
        disabled={disabled}
        onClick={() => onChange(!on)}
        className={`relative shrink-0 w-9 h-5 rounded-full border transition-colors cursor-pointer disabled:opacity-50 ${on ? 'bg-accent border-accent' : 'bg-bg-tertiary border-border'}`}
      >
        <span aria-hidden="true" className={`absolute top-px left-px w-4 h-4 rounded-full bg-white shadow transition-transform motion-reduce:transition-none ${on ? 'translate-x-4' : ''}`} />
      </button>
      <div className="flex-1 min-w-0 text-xs">
        <span className="text-text-primary">Only {PRODUCT}'s own model</span>
        <p id={`${id}-what`} className="text-text-secondary mt-0.5">
          When {PRODUCT}'s own model is off, requests with this key are refused and not sent to {hostedModel}.
        </p>
      </div>
    </div>
  );
}
