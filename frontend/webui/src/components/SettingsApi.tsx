import { useCallback, useEffect, useId, useState } from 'react';
import { fetchApiKeys, revokeApiKey, setKeyOwnModelOnly, fetchUsageStats } from '../lib/api';
import type { ApiKeyInfo, UsageStats } from '../lib/api';
import { ErrorNotice } from './ui/ErrorNotice';
import { ApiQuickAccess } from './ApiQuickAccess';
import { MuninCodeSetup } from './MuninCodeSetup';
import { OwnModelSwitch } from './OwnModelSwitch';
import { useHostedModel } from '../hooks/useHostedModel';
import { SECTION_DIVIDER, SECTION_HEADING } from './settingsUi';
import { splitLine, weightNote } from '../lib/quota';

function formatDate(iso: string | null): string {
  if (!iso) return 'Never';
  const d = new Date(iso);
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(0)}K`;
  return String(n);
}

// Munin Code names each install's key "Munin Code (computer name)".
function isMuninCodeKey(key: ApiKeyInfo): boolean {
  return (key.name || '').startsWith('Munin Code');
}

/** Settings > API & tools: connect a client, Munin Code, then your keys and usage. */
export function SettingsApi() {
  const id = useId();
  const [apiKeys, setApiKeys] = useState<ApiKeyInfo[]>([]);
  const [keysLoad, setKeysLoad] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [keyError, setKeyError] = useState('');
  const [changing, setChanging] = useState<string | null>(null);
  const hostedModel = useHostedModel();
  const [usage, setUsage] = useState<UsageStats | null>(null);

  // Two independent reads, each owning its own failure. They live in the
  // effects, so no setState runs synchronously when an effect fires
  // (react-hooks/set-state-in-effect) and a late response after unmount is
  // dropped. The key list is read again after a key is made or revoked, so
  // `loadKeys` asks for another read rather than performing one.
  const [keysReloadKey, setKeysReloadKey] = useState(0);
  const loadKeys = useCallback(() => setKeysReloadKey(k => k + 1), []);

  useEffect(() => {
    let cancelled = false;
    fetchApiKeys()
      .then(res => {
        if (cancelled) return;
        setApiKeys(res.keys);
        setKeysLoad('ready');
      })
      .catch(() => { if (!cancelled) setKeysLoad('failed'); });
    return () => { cancelled = true; };
  }, [keysReloadKey]);

  useEffect(() => {
    let cancelled = false;
    fetchUsageStats()
      .then(res => { if (!cancelled) setUsage(res); })
      .catch(() => { /* the line just stays away */ });
    return () => { cancelled = true; };
  }, []);

  const retryKeysLoad = () => {
    setKeysLoad('loading');
    loadKeys();
  };

  const handleRevokeKey = async (keyId: string) => {
    if (!confirm('Revoke this API key? It will stop working immediately.')) return;
    setKeyError('');
    try {
      await revokeApiKey(keyId);
      loadKeys();
    } catch {
      setKeyError('Could not revoke the key, so it still works. Please try again.');
    }
  };

  // The switch moves only once the server has stored it: until then the key works as before.
  const handleOwnModel = async (keyId: string, on: boolean) => {
    setKeyError('');
    setChanging(keyId);
    try {
      await setKeyOwnModelOnly(keyId, on);
      setApiKeys(keys => keys.map(k => (k.id === keyId ? { ...k, own_model_only: on } : k)));
    } catch {
      setKeyError('Could not change the key, so it works as before. Please try again.');
    }
    setChanging(null);
  };

  const activeKeys = apiKeys.filter(k => !k.revoked);
  const revokedKeys = apiKeys.filter(k => k.revoked);

  return (
    <>
      <ApiQuickAccess onKeyCreated={loadKeys} />

      <div className={SECTION_DIVIDER} />

      <MuninCodeSetup />

      <div className={SECTION_DIVIDER} />

      <section aria-labelledby={`${id}-keys`}>
        <h3 id={`${id}-keys`} className={SECTION_HEADING}>Your keys</h3>
        <p className="text-sm text-text-secondary mb-4">
          Keys belong to your account, whichever address you sign in with. Only API calls count toward
          the monthly tokens; browser chat is not counted.
        </p>

        {usage?.disabled && (
          <p role="status" className="mb-4 text-sm text-text-primary border border-warning/40 bg-warning/10 rounded-lg px-3 py-2">
            API access paused by an admin. Your keys are kept but refused until it is turned back on.
          </p>
        )}

        {usage && <UsageLine usage={usage} />}

        {keyError && <ErrorNotice message={keyError} className="mb-4" />}

        {activeKeys.length > 0 && (
          <ul className="mb-4 border border-border rounded-lg overflow-hidden">
            {activeKeys.map((key, i) => (
              <li
                key={key.id}
                className={`flex items-center gap-3 px-4 py-3 ${i > 0 ? 'border-t border-border' : ''}`}
              >
                <div className="flex-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-text-primary">
                    <span className="break-words min-w-0">{key.name || 'Untitled'}</span>
                    {isMuninCodeKey(key) && (
                      <span className="text-[10px] uppercase tracking-wide text-accent [[data-theme=light]_&]:text-accent-hover px-1.5 py-0.5 bg-accent/15 rounded">
                        Munin Code
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-text-secondary mt-0.5">
                    <code>{key.key_prefix}…</code>
                    <span>Created {formatDate(key.created_at)}</span>
                    {key.last_used_at && <span>Last used {formatDate(key.last_used_at)}</span>}
                  </div>
                  {key.own_model_only !== undefined && (
                    <OwnModelSwitch
                      on={key.own_model_only}
                      keyName={key.name || 'Untitled'}
                      hostedModel={hostedModel}
                      disabled={changing !== null}
                      onChange={on => handleOwnModel(key.id, on)}
                    />
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => handleRevokeKey(key.id)}
                  aria-label={`Revoke ${key.name || 'Untitled'}`}
                  className="text-xs text-text-secondary hover:text-error transition-colors cursor-pointer flex-shrink-0"
                >
                  Revoke
                </button>
              </li>
            ))}
          </ul>
        )}

        {keysLoad === 'failed' && (
          <ErrorNotice message="Could not load your API keys." onRetry={retryKeysLoad} className="mb-4" />
        )}

        {keysLoad === 'ready' && activeKeys.length === 0 && (
          <p className="text-sm text-text-secondary mb-4">No API keys yet. Generate one above to get started.</p>
        )}

        {revokedKeys.length > 0 && (
          <details>
            <summary className="text-xs text-text-secondary cursor-pointer hover:text-text-primary transition-colors">
              {revokedKeys.length} revoked key{revokedKeys.length > 1 ? 's' : ''}
            </summary>
            <ul className="mt-2 border border-border rounded-lg overflow-hidden">
              {revokedKeys.map((key, i) => (
                <li
                  key={key.id}
                  className={`flex items-center gap-3 px-4 py-3 ${i > 0 ? 'border-t border-border' : ''}`}
                >
                  <div className="flex-1 min-w-0">
                    <div className="text-sm text-text-secondary line-through break-words">{key.name || 'Untitled'}</div>
                    <div className="text-xs text-text-secondary mt-0.5">
                      <code>{key.key_prefix}…</code>
                    </div>
                  </div>
                  <span className="text-xs text-text-secondary">Revoked</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>
    </>
  );
}

// "230K of 1M weighted tokens this month · 42 requests · no rate limit", with
// the input/output split under it and a bar. Each part keeps its words
// together, so a phone breaks between parts only.
function UsageLine({ usage }: { usage: UsageStats }) {
  const { tokens_used, reset_at, tokens_input, tokens_output, input_weight } = usage.current_month;
  const weighted = input_weight !== undefined;
  // null when unlimited; it already includes free tokens granted this month.
  const tokens_limit = usage.current_month.tokens_limit ?? 0;
  const granted = usage.current_month.tokens_granted ?? 0;
  // The gateway counts only API-key traffic against the limit. `requests`
  // also counts browser chat, so the API-only figure is used when present.
  const requests = usage.current_month.api_requests ?? usage.current_month.requests;
  const percent = tokens_limit > 0 ? Math.min(100, (tokens_used / tokens_limit) * 100) : 0;
  const period = reset_at ? `since ${formatDate(reset_at)}` : 'this month';
  const unit = weighted ? 'weighted tokens' : 'tokens';
  const tokens = tokens_limit > 0
    ? `${formatTokens(tokens_used)} of ${formatTokens(tokens_limit)} ${unit} ${period}`
    : `${formatTokens(tokens_used)} ${unit} ${period}`;

  return (
    <div className="mb-4">
      <p className="text-xs text-text-secondary mb-2">
        <span className="whitespace-nowrap text-text-primary">{tokens}</span>{' '}
        <span className="whitespace-nowrap">· {requests} request{requests === 1 ? '' : 's'}</span>{' '}
        <span className="whitespace-nowrap">· no rate limit</span>
        {granted > 0 && <>{' '}<span className="whitespace-nowrap">· includes {formatTokens(granted)} free tokens</span></>}
        {usage.current_month.unlimited && <>{' '}<span className="whitespace-nowrap">· no monthly limit</span></>}
      </p>
      {weighted && (
        <>
          <p className="text-xs text-text-secondary mb-1">{splitLine(tokens_input ?? 0, tokens_output ?? 0, input_weight, formatTokens)}</p>
          <p className="text-xs text-text-secondary mb-2">{weightNote(input_weight)}</p>
        </>
      )}
      {tokens_limit > 0 && (
        <div
          role="progressbar"
          aria-label="Monthly token usage"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(percent)}
          className="w-full h-1.5 bg-bg-tertiary rounded-full overflow-hidden"
        >
          <div
            className={`h-full rounded-full transition-all ${percent > 90 ? 'bg-error' : percent > 70 ? 'bg-warning' : 'bg-accent'}`}
            style={{ width: `${percent}%` }}
          />
        </div>
      )}
    </div>
  );
}
