import { useEffect, useState } from 'react';
import { createApiKey, fetchSystemFacts } from '../lib/api';
import { copyText } from '../lib/copyText';
import { API_PUBLIC_URL } from '../lib/urls';
import { ErrorNotice } from './ui/ErrorNotice';

// Everything an OpenAI-compatible client needs, at the top of the API section:
// the base URL, the model names and a one-click key, each with a copy button.

type CopyState = 'idle' | 'copied' | 'failed';

function quickKeyName(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `Quick key ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function CopyRow({ label, value }: { label: string; value: string }) {
  const [state, setState] = useState<CopyState>('idle');
  const copy = async () => {
    if (await copyText(value)) {
      setState('copied');
      setTimeout(() => setState(s => (s === 'copied' ? 'idle' : s)), 2000);
    } else {
      setState('failed');
    }
  };
  return (
    <div className="flex items-center gap-3 py-2">
      <span className="w-24 flex-shrink-0 text-xs text-text-secondary">{label}</span>
      <code className="flex-1 min-w-0 text-xs bg-bg-primary px-3 py-2 rounded border border-border text-text-primary break-all select-all">
        {value}
      </code>
      <button
        onClick={copy}
        aria-label={`Copy ${label.toLowerCase()}`}
        className="px-3 py-2 bg-bg-primary border border-border rounded-lg text-xs text-text-secondary hover:text-text-primary transition-colors cursor-pointer flex-shrink-0"
      >
        {state === 'copied' ? 'Copied!' : state === 'failed' ? 'Copy failed' : 'Copy'}
      </button>
    </div>
  );
}

export function ApiQuickAccess({ onKeyCreated }: { onKeyCreated?: () => void }) {
  const [served, setServed] = useState<string | null>(null);
  const [display, setDisplay] = useState<string | null>(null);
  const [ctx, setCtx] = useState<number | null>(null);
  const [key, setKey] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [allState, setAllState] = useState<CopyState>('idle');

  useEffect(() => {
    let alive = true;
    fetchSystemFacts()
      .then(f => {
        if (!alive) return;
        setServed(f.backbone?.served_name ?? null);
        setDisplay(f.backbone?.display ?? null);
        setCtx(typeof f.backbone?.context_window === 'number' ? f.backbone.context_window : null);
      })
      .catch(() => { /* the card still works with the alias alone */ });
    return () => { alive = false; };
  }, []);

  const createKey = async () => {
    if (creating) return;
    setCreating(true);
    setError('');
    try {
      const res = await createApiKey(quickKeyName());
      setKey(res.key);
      onKeyCreated?.();
    } catch {
      setError('Could not create a key. Please try again.');
    }
    setCreating(false);
  };

  const envBlock = [
    `OPENAI_BASE_URL=${API_PUBLIC_URL}`,
    `OPENAI_API_KEY=${key ?? 'sk-munin-...'}`,
    'OPENAI_MODEL=munin',
  ].join('\n');

  const copyAll = async () => {
    if (await copyText(envBlock)) {
      setAllState('copied');
      setTimeout(() => setAllState(s => (s === 'copied' ? 'idle' : s)), 2000);
    } else {
      setAllState('failed');
    }
  };

  return (
    <section aria-label="API connection details" className="mb-6 p-4 bg-bg-secondary border border-border rounded-lg">
      <h4 className="text-sm font-medium text-text-primary mb-1">Connect a client</h4>
      <p className="text-xs text-text-secondary mb-2">
        Any OpenAI-compatible client works with these three values.
      </p>
      <CopyRow label="Base URL" value={API_PUBLIC_URL} />
      <CopyRow label="Model" value="munin" />
      <p className="text-xs text-text-secondary pl-27 -mt-1 mb-1">
        <code>munin</code> always means the model that is serving now
        {display ? <>, today {display}</> : null}
        {ctx ? <> with a {ctx.toLocaleString('en-US')}-token context window</> : null}. Use it so your setup survives model changes.
      </p>
      {served && <CopyRow label="Exact model" value={served} />}

      {key ? (
        <>
          <CopyRow label="API key" value={key} />
          <p className="text-xs text-text-primary pl-27 -mt-1 mb-1">
            Save it now, it is not shown again. It is listed below and can be revoked there.
          </p>
        </>
      ) : (
        <div className="flex items-center gap-3 py-2">
          <span className="w-24 flex-shrink-0 text-xs text-text-secondary">API key</span>
          <button
            onClick={createKey}
            disabled={creating}
            className="px-4 py-2 bg-accent text-bg-primary rounded-lg text-sm font-medium hover:bg-accent-hover transition-colors cursor-pointer disabled:opacity-50"
          >
            {creating ? 'Creating...' : 'Generate a key'}
          </button>
        </div>
      )}
      {error && <ErrorNotice message={error} className="mt-2" />}

      <div className="flex items-center justify-between gap-3 mt-3 pt-3 border-t border-border">
        <span className="text-xs text-text-secondary">
          {key ? 'Copy all three as environment variables:' : 'Copy as environment variables (add your key):'}
        </span>
        <button
          onClick={copyAll}
          aria-label="Copy as environment variables"
          className="px-3 py-2 bg-bg-primary border border-border rounded-lg text-xs text-text-secondary hover:text-text-primary transition-colors cursor-pointer flex-shrink-0"
        >
          {allState === 'copied' ? 'Copied!' : allState === 'failed' ? 'Copy failed' : 'Copy all'}
        </button>
      </div>
    </section>
  );
}
