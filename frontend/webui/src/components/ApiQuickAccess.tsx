import { useEffect, useId, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import { ApiPausedError, createApiKey, fetchSystemFacts } from '../lib/api';
import { API_PUBLIC_URL } from '../lib/urls';
import { CopyButton } from './ui/CopyButton';
import { CopyField } from './ui/CopyField';
import { ErrorNotice } from './ui/ErrorNotice';

// Everything an OpenAI-compatible client needs, at the top of the API section:
// the base URL, the model names, a key (named or not) and ready-to-paste
// examples that carry the new key once one was generated.

const KEY_PLACEHOLDER = 'sk-munin-...';

function quickKeyName(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `Quick key ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

type Example = 'env' | 'python' | 'curl';

const EXAMPLES: { id: Example; label: string; copyLabel: string }[] = [
  { id: 'env', label: 'Environment', copyLabel: 'Copy environment variables' },
  { id: 'python', label: 'Python', copyLabel: 'Copy Python example' },
  { id: 'curl', label: 'curl', copyLabel: 'Copy curl example' },
];

function exampleText(which: Example, key: string): string {
  switch (which) {
    case 'env':
      return [
        `OPENAI_BASE_URL=${API_PUBLIC_URL}`,
        `OPENAI_API_KEY=${key}`,
        'OPENAI_MODEL=munin',
      ].join('\n');
    case 'python':
      // "munin" is the stable model alias (raw mode maps it to whatever model
      // is serving), so the snippet names no backbone and never goes stale.
      return `from openai import OpenAI

client = OpenAI(
    api_key="${key}",
    base_url="${API_PUBLIC_URL}"
)

response = client.chat.completions.create(
    model="munin",
    messages=[{"role": "user", "content": "Hello!"}]
)

print(response.choices[0].message.content)`;
    case 'curl':
      return `curl ${API_PUBLIC_URL}/chat/completions \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "munin", "messages": [{"role": "user", "content": "Hello!"}]}'`;
  }
}

export interface ApiQuickAccessProps {
  /** Called after a key was created, e.g. to reload the key list. */
  onKeyCreated?: () => void;
}

export function ApiQuickAccess({ onKeyCreated }: ApiQuickAccessProps = {}) {
  const id = useId();
  const [served, setServed] = useState<string | null>(null);
  const [display, setDisplay] = useState<string | null>(null);
  const [ctx, setCtx] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [key, setKey] = useState<string | null>(null);
  const [keyName, setKeyName] = useState('');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [example, setExample] = useState<Example>('env');
  const [exampleCopyFailed, setExampleCopyFailed] = useState(false);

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

  const createKey = async (e?: FormEvent) => {
    e?.preventDefault();
    if (creating) return;
    setCreating(true);
    setError('');
    const chosen = name.trim() || quickKeyName();
    try {
      const res = await createApiKey(chosen);
      setKey(res.key);
      setKeyName(chosen);
      setName('');
      onKeyCreated?.();
    } catch (err) {
      setError(err instanceof ApiPausedError ? err.message : 'Could not create a key. Please try again.');
    }
    setCreating(false);
  };

  const tabId = (ex: Example) => `${id}-ex-${ex}`;
  const choose = (ex: Example, focus = false) => {
    setExample(ex);
    setExampleCopyFailed(false);
    if (focus) document.getElementById(tabId(ex))?.focus();
  };
  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const i = EXAMPLES.findIndex(x => x.id === example);
    const last = EXAMPLES.length - 1;
    const next = e.key === 'ArrowRight' ? (i === last ? 0 : i + 1)
      : e.key === 'ArrowLeft' ? (i === 0 ? last : i - 1)
      : e.key === 'Home' ? 0
      : e.key === 'End' ? last
      : -1;
    if (next < 0) return;
    e.preventDefault();
    choose(EXAMPLES[next].id, true);
  };

  const current = EXAMPLES.find(x => x.id === example) ?? EXAMPLES[0];
  const snippet = exampleText(example, key ?? KEY_PLACEHOLDER);

  return (
    <section aria-labelledby={`${id}-h`} className="mb-6 p-4 bg-bg-secondary border border-border rounded-lg">
      <h4 id={`${id}-h`} className="text-sm font-medium text-text-primary mb-1">Connect a client</h4>
      <p className="text-xs text-text-secondary mb-2">
        Any OpenAI-compatible client works with a base URL, a model and a key.
      </p>
      <CopyField label="Base URL" value={API_PUBLIC_URL} />
      <CopyField
        label="Model"
        value="munin"
        hint={<>
          <code>munin</code> always means the model that is serving now
          {display ? <>, today {display}</> : null}
          {ctx ? <> with a {ctx.toLocaleString('en-US')}-token context window</> : null}. Use it so your setup survives model changes.
        </>}
      />
      {served && <CopyField label="Exact model" value={served} />}

      <div className="mt-3 pt-3 border-t border-border">
        {key && (
          <div className="mb-3">
            <CopyField
              label="API key"
              value={key}
              copyLabel="Copy API key"
              hint={<span className="text-text-primary">
                Save it now, it is not shown again. "{keyName}" is listed under Your keys, where you can revoke it.
              </span>}
            />
          </div>
        )}
        <form onSubmit={createKey} className="flex flex-wrap items-end gap-3">
          <label className="flex-1 min-w-[10rem] text-xs text-text-secondary">
            Key name (optional)
            <input
              type="text"
              value={name}
              onChange={e => setName(e.target.value)}
              placeholder="e.g. laptop"
              maxLength={100}
              className="block w-full mt-1 px-3 py-2 bg-bg-tertiary border border-border rounded-lg text-sm text-text-primary placeholder-text-secondary outline-none focus:border-text-secondary transition-colors"
            />
          </label>
          <button
            type="submit"
            disabled={creating}
            className="px-4 py-2 bg-accent text-bg-primary rounded-lg text-sm font-medium hover:bg-accent-hover transition-colors cursor-pointer disabled:opacity-50"
          >
            {creating ? 'Creating…' : key ? 'Generate another key' : 'Generate a key'}
          </button>
        </form>
        {!key && (
          <p className="text-xs text-text-secondary mt-1">Without a name it is called "Quick key" with today's date and time.</p>
        )}
        {error && <ErrorNotice message={error} className="mt-2" />}
      </div>

      <div className="mt-4 pt-3 border-t border-border">
        <div className="flex items-center justify-between gap-3 mb-2">
          <div role="tablist" aria-label="Examples" className="inline-flex rounded-lg border border-border overflow-hidden text-xs">
            {EXAMPLES.map(ex => (
              <button
                key={ex.id}
                id={tabId(ex.id)}
                role="tab"
                type="button"
                aria-selected={example === ex.id}
                aria-controls={`${id}-ex-panel`}
                tabIndex={example === ex.id ? 0 : -1}
                onClick={() => choose(ex.id)}
                onKeyDown={onTabKey}
                className={`px-3 py-1.5 cursor-pointer transition-colors ${example === ex.id ? 'bg-bg-tertiary text-text-primary' : 'text-text-secondary hover:text-text-primary'}`}
              >
                {ex.label}
              </button>
            ))}
          </div>
          <CopyButton
            text={snippet}
            label={current.copyLabel}
            onResult={r => setExampleCopyFailed(r === 'failed')}
          />
        </div>
        <div id={`${id}-ex-panel`} role="tabpanel" aria-labelledby={tabId(example)}>
          {/* Wrapped rather than scrolled, so the whole call shows on a phone. */}
          <pre
            data-testid="api-example"
            className="bg-bg-primary border border-border rounded-lg p-3 text-xs text-text-primary whitespace-pre-wrap wrap-anywhere select-all"
          >{snippet}</pre>
          {exampleCopyFailed && (
            <p className="text-xs text-error mt-1">Select the text above and copy it by hand.</p>
          )}
          <p className="text-xs text-text-secondary mt-1">
            {key ? 'Your new key is filled in.' : 'Generate a key above to fill in your key.'}
          </p>
        </div>
      </div>
    </section>
  );
}
