// The "Access to Munin" part of the user edit dialog: block a user from all of
// Munin, or let them in again (gateway /api/admin/user-blocks). Unlike pausing
// the API keys below it, a block also covers the browser and running work.

import { useId, useState } from 'react';
import { setUserBlocked } from '../../lib/api';
import { HAS } from '../../lib/installation';
import type { UserBlock, UserBlockResult } from '../../lib/api';
import { Dialog } from '../ui/Dialog';
import { ErrorNotice } from '../ui/ErrorNotice';
import { blockedLine } from './blockText';
import { SECONDARY_BUTTON } from './formControls';
import { PRODUCT } from '../../lib/product';

const BUTTON = 'shrink-0 text-xs px-2.5 py-1.5 rounded-lg cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap border';
const MAX_REASON = 500;

export function BlockAccessSection({ userKey, name, block, loaded, loadError, onRetry, onChanged }: {
  userKey: string;
  name: string;
  /** The user's entry in the list of blocked users, if there is one. */
  block?: UserBlock;
  loaded: boolean;
  loadError: string | null;
  onRetry: () => void;
  onChanged: (result: UserBlockResult) => void;
}) {
  const id = useId();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<UserBlockResult | null>(null);

  async function change(blocked: boolean, reason?: string) {
    if (busy) return;
    setBusy(true);
    setErr(null);
    setResult(null);
    try {
      const r = await setUserBlocked(userKey, blocked, reason);
      setResult(r);
      setAsking(false);
      onChanged(r);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed');
    } finally {
      setBusy(false);
    }
  }

  const blocked = !!block?.blocked;

  return (
    <section aria-labelledby={`${id}-title`} className="space-y-3 border-t border-border pt-3">
      <h3 id={`${id}-title`} className="text-sm font-medium text-text-primary">Access to {PRODUCT}</h3>
      {/* Without the list nobody knows which of the two buttons is right. */}
      {!loaded && loadError && (
        <ErrorNotice message={`Could not load whether this user is blocked: ${loadError}`} onRetry={onRetry} />
      )}
      {!loaded && !loadError && <p className="text-xs text-text-secondary">Loading access...</p>}
      {loaded && (
        <div className="flex items-start gap-3">
          <div className="flex-1 min-w-0">
            <p className="text-sm text-text-primary wrap-anywhere">{blocked ? blockedLine(block) : 'Not blocked'}</p>
            <p className="text-[11px] text-text-secondary mt-0.5 wrap-anywhere">
              {blocked
                ? block.reason ? `Reason: ${block.reason}` : 'No reason was given.'
                : HAS.apiKeys ? 'Blocking closes the browser, the API and Munin Code for this user.' : `Blocking closes ${PRODUCT} for this user.`}
            </p>
            {/* Always there, so that a screen reader announces the text put into it. */}
            <p role="status" className="text-xs text-text-primary mt-1">{result && resultText(result)}</p>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              if (blocked) { void change(false); return; }
              setErr(null);
              setAsking(true);
            }}
            className={`${BUTTON} ${blocked ? 'border-border text-text-secondary hover:text-text-primary' : 'border-error/50 text-error hover:bg-error/10'}`}
          >
            {blocked ? (busy ? 'Unblocking...' : 'Unblock') : 'Block access'}
          </button>
        </div>
      )}
      {err && !asking && <div role="alert" className="text-xs text-error">{err}</div>}
      {asking && (
        <ConfirmBlock
          name={name}
          busy={busy}
          error={err}
          onCancel={() => { setAsking(false); setErr(null); }}
          onConfirm={reason => void change(true, reason)}
        />
      )}
    </section>
  );
}

function resultText(r: UserBlockResult): string {
  const done = r.blocked ? 'Access is closed.' : 'Access is open again.';
  if (r.confirmed) return done;
  // Only the part that stops work, or signs people in, can still be at that. A
  // standby that is switched off never answers, and nothing runs there.
  if (r.blocked && r.waiting.includes('backend')) return `${done} ${PRODUCT} is still stopping running work.`;
  if (!r.blocked && r.waiting.includes('munin-auth')) return `${done} It can take a moment until signing in works.`;
  return `${done} One part of ${PRODUCT} has not answered yet and will be told as soon as it does.`;
}

function ConfirmBlock({ name, busy, error, onCancel, onConfirm }: {
  name: string;
  busy: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const id = useId();
  const [reason, setReason] = useState('');
  // The answer decides what the page shows, so the question stays until it is there.
  const cancel = () => { if (!busy) onCancel(); };
  return (
    <Dialog
      title={`Block ${name}?`}
      role="alertdialog"
      descriptionId={`${id}-what`}
      onClose={cancel}
      closeOnBackdrop={!reason.trim()}
      footer={
        <>
          <button type="button" onClick={cancel} disabled={busy} className={`${SECONDARY_BUTTON} disabled:opacity-50`}>Cancel</button>
          <button
            type="submit"
            form={`${id}-form`}
            disabled={busy}
            className="text-sm px-3 py-1.5 rounded-lg font-medium border border-error text-error hover:bg-error/10 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          >{busy ? 'Blocking...' : 'Block access'}</button>
        </>
      }
    >
      <form
        id={`${id}-form`}
        className="space-y-3"
        onSubmit={e => { e.preventDefault(); onConfirm(reason.trim()); }}
      >
        <ul id={`${id}-what`} className="list-disc pl-5 space-y-1 text-sm text-text-primary">
          <li>{HAS.apiKeys ? 'They are signed out everywhere, and their API keys stop working.' : `They cannot open ${PRODUCT} any more. The rest of the application is not affected.`}</li>
          <li>Running answers and Deep Research stop.</li>
          <li>Cluster jobs that already run go on. New ones are refused.</li>
          <li>Nothing is deleted. Documents they shared stay shared.</li>
        </ul>
        <p className="text-xs text-text-secondary">You can unblock them at any time.</p>
        <div>
          <label htmlFor={`${id}-reason`} className="block text-xs text-text-secondary mb-1">Reason (optional, only admins see it)</label>
          <input
            id={`${id}-reason`}
            type="text"
            value={reason}
            maxLength={MAX_REASON}
            onChange={e => setReason(e.target.value)}
            className="w-full bg-bg-primary border border-border rounded-lg px-3 py-1.5 text-sm text-text-primary focus:outline-none focus:border-text-secondary"
          />
        </div>
        {error && <div role="alert" className="text-xs text-error">{error}</div>}
      </form>
    </Dialog>
  );
}
