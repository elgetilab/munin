import { useId, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { ApiPausedError, createMuninCodeConnect } from '../lib/api';
import type { MuninCodeConnect } from '../lib/api';
import { DOCS_URL } from '../lib/urls';
import { CopyButton } from './ui/CopyButton';
import { ErrorNotice } from './ui/ErrorNotice';
import { PRODUCT } from '../lib/product';

// Munin Code: upstream Qwen Code, set up to talk to Munin. The panel asks the
// gateway for a one-time install command; the API key itself never shows here.
// The installer redeems the code and gets its own key, named after the computer.

type Platform = 'windows' | 'linux';

const PLATFORMS: { id: Platform; label: string; steps: string }[] = [
  { id: 'windows', label: 'Windows', steps: 'Open PowerShell, paste the command and press Enter.' },
  { id: 'linux', label: 'Linux', steps: 'Open a terminal, paste the command and press Enter.' },
];

function guessPlatform(): Platform {
  if (typeof navigator === 'undefined') return 'windows';
  return /linux|x11/i.test(navigator.userAgent) && !/android/i.test(navigator.userAgent) ? 'linux' : 'windows';
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

interface MuninCodeSetupProps {
  // 'settings' (default): the card on the Settings page, with its own heading
  // and intro, above the API key list. 'dialog': inside the header's Munin Code
  // dialog, which brings its own heading and intro.
  variant?: 'settings' | 'dialog';
}

export function MuninCodeSetup({ variant = 'settings' }: MuninCodeSetupProps = {}) {
  const inSettings = variant === 'settings';
  const id = useId();
  const [platform, setPlatform] = useState<Platform>(guessPlatform);
  const [connect, setConnect] = useState<MuninCodeConnect | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [copyFailed, setCopyFailed] = useState(false);

  const getCommand = async () => {
    if (loading) return;
    setLoading(true);
    setError('');
    setCopyFailed(false);
    try {
      setConnect(await createMuninCodeConnect());
    } catch (err) {
      setConnect(null);
      setError(err instanceof ApiPausedError ? err.message : 'Could not create an install command. Please try again.');
    } finally {
      setLoading(false);
    }
  };

  const command = connect ? connect[platform] : '';
  const current = PLATFORMS.find(p => p.id === platform) ?? PLATFORMS[0];
  const until = connect ? formatTime(connect.expires_at) : '';

  const tabId = (p: Platform) => `${id}-tab-${p}`;
  const choose = (p: Platform, focus = false) => {
    setPlatform(p);
    setCopyFailed(false);
    if (focus) document.getElementById(tabId(p))?.focus();
  };
  // ARIA tabs: arrows move and select (wrapping), Home and End jump.
  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const i = PLATFORMS.findIndex(p => p.id === platform);
    const last = PLATFORMS.length - 1;
    const next = e.key === 'ArrowRight' ? (i === last ? 0 : i + 1)
      : e.key === 'ArrowLeft' ? (i === 0 ? last : i - 1)
      : e.key === 'Home' ? 0
      : e.key === 'End' ? last
      : -1;
    if (next < 0) return;
    e.preventDefault();
    choose(PLATFORMS[next].id, true);
  };

  return (
    <section aria-labelledby={inSettings ? `${id}-h` : undefined}>
      {inSettings && (
        <>
          <h3 id={`${id}-h`} className="text-lg font-semibold text-text-primary mb-2">Munin Code</h3>
          <p className="text-sm text-text-secondary mb-4">
            A terminal coding assistant on your computer, powered by Qwen Code and connected to {PRODUCT}.{' '}
            <a href={`${DOCS_URL}/guide.html#munin-code`} className="text-accent hover:underline">How it works</a>
          </p>
        </>
      )}

      <div role="tablist" aria-label="Your computer" className="inline-flex rounded-lg border border-border overflow-hidden text-sm mb-4">
        {PLATFORMS.map(p => (
          <button
            key={p.id}
            id={tabId(p.id)}
            role="tab"
            type="button"
            aria-selected={platform === p.id}
            aria-controls={`${id}-panel`}
            tabIndex={platform === p.id ? 0 : -1}
            onClick={() => choose(p.id)}
            onKeyDown={onTabKey}
            className={`px-4 py-1.5 cursor-pointer transition-colors ${platform === p.id ? 'bg-bg-tertiary text-text-primary' : 'text-text-secondary hover:text-text-primary'}`}
          >
            {p.label}
          </button>
        ))}
      </div>

      <div id={`${id}-panel`} role="tabpanel" aria-labelledby={tabId(platform)}>
        {!connect && (
          <button
            onClick={getCommand}
            disabled={loading}
            className="px-4 py-2 bg-accent text-bg-primary rounded-lg text-sm font-medium hover:bg-accent-hover transition-colors cursor-pointer disabled:opacity-50"
          >
            {loading ? 'Creating…' : 'Get install command'}
          </button>
        )}

        {connect && (
          <div className="mb-2">
            <ol className="list-decimal pl-5 text-sm text-text-secondary space-y-1 mb-3">
              <li>Copy the command.</li>
              <li>{current.steps}</li>
              <li>Then start it with <code className="text-text-primary">munin-code</code> in your project folder.</li>
            </ol>
            <div className="flex items-start gap-2">
              <pre
                data-testid="munin-code-command"
                className="flex-1 min-w-0 bg-bg-secondary border border-border rounded-lg p-3 text-xs text-text-primary whitespace-pre-wrap wrap-anywhere select-all"
              >{command}</pre>
              <CopyButton
                text={command}
                label="Copy install command"
                onResult={r => setCopyFailed(r === 'failed')}
              />
            </div>
            {copyFailed && (
              <p className="text-xs text-error mt-1">Select the command above and copy it by hand.</p>
            )}
            <p className="text-xs text-text-secondary mt-1">
              Valid for 15 minutes{until ? ` (until ${until})` : ''}, works once.{' '}
              <button
                onClick={getCommand}
                disabled={loading}
                className="text-accent hover:text-accent-hover cursor-pointer disabled:opacity-50"
              >
                {loading ? 'Creating…' : 'Get a new command'}
              </button>
            </p>
          </div>
        )}

        {error && <ErrorNotice message={error} className="mt-3" />}
      </div>

      <p className="text-xs text-text-secondary mt-4">
        Each install gets its own API key, listed {inSettings ? 'under Your keys' : 'in Settings under API & tools, Your keys'} as
        "Munin Code (computer name)". Revoke it there to disconnect that computer.
      </p>
    </section>
  );
}
