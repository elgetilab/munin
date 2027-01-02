// The "API access" part of the user edit dialog: pause a user's API keys,
// see this month's API tokens against their limit, reset the count, give free
// tokens for this month, and pick the limit (quotas.yml default, a custom
// number, or none). Every action applies at once (gateway /api/admin/api-access).

import { useEffect, useId, useState } from 'react';
import type { FormEvent } from 'react';
import {
  fetchApiAccess,
  grantApiTokens,
  resetApiUsage,
  setUserKeyOwnModelOnly,
  updateApiAccess,
} from '../../lib/api';
import type { ApiAccess, ApiAccessLedgerEntry, ApiLimitMode } from '../../lib/api';
import { OwnModelSwitch } from '../OwnModelSwitch';
import { useHostedModel } from '../../hooks/useHostedModel';
import { ErrorNotice } from '../ui/ErrorNotice';
import { formatTokens, parseTokens } from './tokenAmounts';
import { splitLine, weightNote } from '../../lib/quota';
import { PRODUCT } from '../../lib/product';

const CONTROL = 'bg-bg-primary border border-border rounded-lg px-3 py-1.5 text-sm text-text-primary placeholder:text-text-secondary focus:outline-none focus:border-text-secondary';
const SMALL_BUTTON = 'text-xs px-2.5 py-1.5 rounded-lg cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap';
const ACCENT_BUTTON = `${SMALL_BUTTON} bg-accent/15 text-accent hover:bg-accent/25 [[data-theme=light]_&]:text-accent-hover`;
const PLAIN_BUTTON = `${SMALL_BUTTON} border border-border text-text-secondary hover:text-text-primary`;

function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function ledgerText(e: ApiAccessLedgerEntry): string {
  switch (e.kind) {
    case 'grant': return `Granted ${formatTokens(e.tokens ?? 0)} free tokens`;
    case 'reset': return 'Reset the usage count';
    case 'disable': return 'Paused API access';
    case 'enable': return 'Turned API access back on';
    case 'limit': return e.tokens ? `Set the limit to ${formatTokens(e.tokens)}` : 'Changed the limit';
    case 'own_model': return `Changed "Only ${PRODUCT}'s own model" of a key`;
  }
}

// The limit entry's reason is stored as "<mode>" or "<mode>: <reason>".
function ledgerReason(e: ApiAccessLedgerEntry): string | null {
  if (e.kind !== 'limit' || !e.reason) return e.reason;
  const [mode, ...rest] = e.reason.split(': ');
  const label = mode === 'unlimited' ? 'no limit' : mode === 'default' ? 'the default' : null;
  const text = rest.join(': ');
  return [label && !e.tokens ? `to ${label}` : null, text || null].filter(Boolean).join(', ') || null;
}

export function ApiAccessSection({ userKey, onChanged }: { userKey: string; onChanged?: () => void }) {
  const id = useId();
  const [access, setAccess] = useState<ApiAccess | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [grant, setGrant] = useState('');
  const [mode, setMode] = useState<ApiLimitMode>('default');
  const [custom, setCustom] = useState('');
  const [note, setNote] = useState('');
  const hostedModel = useHostedModel();

  useEffect(() => {
    let cancelled = false;
    fetchApiAccess(userKey)
      .then(a => {
        if (cancelled) return;
        setAccess(a);
        setMode(a.limit_mode);
        setCustom(a.limit_mode === 'custom' && a.base_limit ? String(a.base_limit) : '');
        setNote(a.note);
        setLoadError(null);
      })
      .catch(e => { if (!cancelled) setLoadError(e instanceof Error ? e.message : 'Failed to load'); });
    return () => { cancelled = true; };
  }, [userKey, reloadKey]);

  async function run(key: string, fn: () => Promise<ApiAccess>, after?: () => void) {
    if (busy) return;
    setBusy(key);
    setErr(null);
    try {
      const a = await fn();
      setAccess(a);
      after?.();
      onChanged?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed');
    } finally {
      setBusy(null);
    }
  }

  if (loadError) {
    return (
      <Section id={id}>
        <ErrorNotice message={`Could not load API access: ${loadError}`} onRetry={() => setReloadKey(k => k + 1)} />
      </Section>
    );
  }
  if (!access) {
    return <Section id={id}><p className="text-xs text-text-secondary">Loading API access...</p></Section>;
  }

  const enabled = !access.disabled;
  const why = reason.trim() || undefined;
  const grantTokens = parseTokens(grant);
  const customTokens = parseTokens(custom);
  const limitDirty =
    mode !== access.limit_mode ||
    (mode === 'custom' && customTokens !== access.base_limit) ||
    note.trim() !== access.note;
  const limitValid = mode !== 'custom' || customTokens !== null;

  const toggle = () => run('toggle', () => updateApiAccess(userKey, { disabled: enabled, reason: why }), () => setReason(''));

  const reset = () => {
    if (!confirm(`Reset this month's API usage count to 0? Usage records are kept; only the count toward the limit starts again.`)) return;
    run('reset', () => resetApiUsage(userKey, why), () => setReason(''));
  };

  const submitGrant = (e: FormEvent) => {
    e.preventDefault();
    if (grantTokens === null) return;
    run('grant', () => grantApiTokens(userKey, grantTokens, why), () => { setGrant(''); setReason(''); });
  };

  const submitLimit = (e: FormEvent) => {
    e.preventDefault();
    if (!limitDirty || !limitValid) return;
    run('limit', () => updateApiAccess(userKey, {
      limit_mode: mode,
      ...(mode === 'custom' && customTokens !== null ? { limit: customTokens } : {}),
      note: note.trim(),
      reason: why,
    }), () => setReason(''));
  };

  const limit = access.limit;
  const percent = limit ? Math.min(100, (access.used / limit) * 100) : 0;
  const defaultLabel = access.default_limit === null ? 'Default (no limit)' : `Default (${formatTokens(access.default_limit)})`;

  return (
    <Section id={id}>
      <div className="flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <label htmlFor={`${id}-on`} className="block text-sm text-text-primary">API keys work</label>
          <p className="text-[11px] text-text-secondary mt-0.5">
            {enabled
              ? `${access.active_keys} active key${access.active_keys === 1 ? '' : 's'}. Browser chat is not affected by anything here.`
              : `Paused: ${access.active_keys} key${access.active_keys === 1 ? ' is' : 's are'} kept but refused, and no new keys can be made. Browser chat still works.`}
          </p>
        </div>
        <button
          id={`${id}-on`}
          type="button"
          role="switch"
          aria-checked={enabled}
          disabled={!!busy}
          onClick={toggle}
          className={`relative shrink-0 w-11 h-6 mt-0.5 rounded-full transition-colors cursor-pointer disabled:opacity-50 ${enabled ? 'bg-accent' : 'bg-bg-tertiary border border-border'}`}
        >
          <span aria-hidden="true" className={`absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform motion-reduce:transition-none ${enabled ? 'translate-x-5' : ''}`} />
        </button>
      </div>

      {!!access.keys?.length && (
        <ul aria-label="API keys" className="border border-border rounded-lg overflow-hidden">
          {access.keys.map((k, i) => (
            <li key={k.id} className={`px-3 py-2 ${i > 0 ? 'border-t border-border' : ''}`}>
              <div className="flex flex-wrap gap-x-2 text-xs">
                <span className="text-text-primary break-words min-w-0">{k.name || 'Untitled'}</span>
                <code className="text-text-secondary">{k.key_prefix}…</code>
              </div>
              <OwnModelSwitch
                on={!!k.own_model_only}
                keyName={k.name || 'Untitled'}
                hostedModel={hostedModel}
                disabled={!!busy}
                onChange={on => run(k.id, () => setUserKeyOwnModelOnly(userKey, k.id, on))}
              />
            </li>
          ))}
        </ul>
      )}

      <div>
        <p className="text-xs text-text-secondary mb-1.5">
          <span className="text-text-primary whitespace-nowrap">
            {formatTokens(access.used)}{limit !== null ? ` of ${formatTokens(limit)}` : ''}{access.input_weight !== undefined ? ' weighted' : ''} tokens
          </span>{' '}
          <span className="whitespace-nowrap">
            {access.reset_at ? `since the reset on ${formatWhen(access.reset_at)}` : `in ${access.month}`}
          </span>
          {access.granted > 0 && <>{' '}<span className="whitespace-nowrap">· includes {formatTokens(access.granted)} free</span></>}
          {limit === null && <>{' '}<span className="whitespace-nowrap">· no limit</span></>}
        </p>
        {access.input_weight !== undefined && (
          <p className="text-[11px] text-text-secondary mb-1.5">
            {splitLine(access.tokens_input ?? 0, access.tokens_output ?? 0, access.input_weight, formatTokens)}.{' '}
            {weightNote(access.input_weight)}
          </p>
        )}
        {limit !== null && (
          <div
            role="progressbar"
            aria-label="API tokens used toward the monthly limit"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(percent)}
            className="w-full h-1.5 bg-bg-tertiary rounded-full overflow-hidden"
          >
            <div
              className={`h-full rounded-full ${percent > 90 ? 'bg-error' : percent > 70 ? 'bg-warning' : 'bg-accent'}`}
              style={{ width: `${percent}%` }}
            />
          </div>
        )}
      </div>

      <div>
        <label htmlFor={`${id}-reason`} className="block text-xs text-text-secondary mb-1">Reason (optional, kept with the next change)</label>
        <input
          id={`${id}-reason`}
          type="text"
          value={reason}
          onChange={e => setReason(e.target.value)}
          placeholder="e.g. thesis deadline"
          className={`${CONTROL} w-full`}
        />
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <form className="flex items-end gap-2 flex-1 min-w-[14rem]" onSubmit={submitGrant}>
          <div className="flex-1 min-w-0">
            <label htmlFor={`${id}-grant`} className="block text-xs text-text-secondary mb-1">Free tokens for {access.month}</label>
            <input
              id={`${id}-grant`}
              type="text"
              inputMode="numeric"
              value={grant}
              onChange={e => setGrant(e.target.value)}
              placeholder="e.g. 500k or 1M"
              aria-invalid={grant.trim() !== '' && grantTokens === null}
              className={`${CONTROL} w-full`}
            />
          </div>
          <button type="submit" disabled={grantTokens === null || !!busy} className={ACCENT_BUTTON}>
            {busy === 'grant' ? 'Granting...' : grantTokens ? `Grant ${formatTokens(grantTokens)}` : 'Grant'}
          </button>
        </form>
        <button type="button" onClick={reset} disabled={!!busy || access.used === 0} className={PLAIN_BUTTON}>
          {busy === 'reset' ? 'Resetting...' : 'Reset usage to 0'}
        </button>
      </div>

      <form className="space-y-2" onSubmit={submitLimit}>
        <div className="flex flex-wrap items-end gap-2">
          <div>
            <label htmlFor={`${id}-mode`} className="block text-xs text-text-secondary mb-1">Monthly limit</label>
            <select
              id={`${id}-mode`}
              value={mode}
              onChange={e => setMode(e.target.value as ApiLimitMode)}
              className={`${CONTROL} cursor-pointer`}
            >
              <option value="default">{defaultLabel}</option>
              <option value="custom">Custom</option>
              <option value="unlimited">No limit</option>
            </select>
          </div>
          {mode === 'custom' && (
            <div className="flex-1 min-w-[8rem]">
              <label htmlFor={`${id}-custom`} className="block text-xs text-text-secondary mb-1">Tokens per month</label>
              <input
                id={`${id}-custom`}
                type="text"
                inputMode="numeric"
                value={custom}
                onChange={e => setCustom(e.target.value)}
                placeholder="e.g. 5M"
                aria-invalid={custom.trim() !== '' && customTokens === null}
                className={`${CONTROL} w-full`}
              />
            </div>
          )}
        </div>
        <div>
          <label htmlFor={`${id}-note`} className="block text-xs text-text-secondary mb-1">Admin note</label>
          <input
            id={`${id}-note`}
            type="text"
            value={note}
            onChange={e => setNote(e.target.value)}
            placeholder="only admins see this"
            className={`${CONTROL} w-full`}
          />
        </div>
        <div className="flex justify-end">
          <button type="submit" disabled={!limitDirty || !limitValid || !!busy} className={ACCENT_BUTTON}>
            {busy === 'limit' ? 'Saving...' : 'Save limit and note'}
          </button>
        </div>
      </form>

      {err && <div role="alert" className="text-xs text-error">{err}</div>}

      {access.ledger.length > 0 && (
        <details>
          <summary className="text-xs text-text-secondary cursor-pointer hover:text-text-primary">
            Last changes ({access.ledger.length})
          </summary>
          <ul className="mt-2 space-y-1">
            {access.ledger.map((e, i) => {
              const r = ledgerReason(e);
              return (
                <li key={`${e.at}-${i}`} className="text-[11px] text-text-secondary">
                  <span className="text-text-primary">{ledgerText(e)}</span>
                  {r && <span>: {r}</span>}
                  <span className="block">{formatWhen(e.at)}{e.by ? `, by ${e.by}` : ''}</span>
                </li>
              );
            })}
          </ul>
        </details>
      )}
    </Section>
  );
}

function Section({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <section aria-labelledby={`${id}-title`} className="space-y-3 border-t border-border pt-3">
      <h3 id={`${id}-title`} className="text-sm font-medium text-text-primary">API access</h3>
      {children}
    </section>
  );
}
