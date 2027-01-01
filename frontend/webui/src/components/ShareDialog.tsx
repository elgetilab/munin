import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { changeCollection, findPerson, type Collection, type Collections } from '../lib/api';
import { HAS } from '../lib/installation';
import { Dialog } from './ui/Dialog';
import { ErrorNotice } from './ui/ErrorNotice';
import { FIELD_LABEL, PRIMARY_BUTTON, TEXT_INPUT } from './settingsUi';
import { PRODUCT } from '../lib/product';

interface ShareDialogProps {
  collection: Collection;
  options: Pick<Collections, 'can_share' | 'can_share_with_everyone' | 'groups'>;
  onChange: (collection: Collection) => void;
  onClose: () => void;
}

/** Who may read a collection. Every change is made at once: there is no Save. */
export function ShareDialog({ collection, options, onChange, onClose }: ShareDialogProps) {
  const id = useId();
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [said, setSaid] = useState('');

  const has = (key: string) => collection.readers.some(r => r.key === key);
  const groups = options.groups.filter(g => !has(g.key));

  const run = async (work: () => Promise<string>) => {
    if (busy) return;
    setBusy(true);
    setError('');
    setSaid('');
    try {
      setSaid(await work());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong. Please try again.');
    } finally {
      setBusy(false);
    }
  };
  const add = (key: string, name: string) => run(async () => {
    onChange(await changeCollection(collection.id, { add: [key] }));
    return `Shared with ${name}.`;
  });
  const remove = (key: string, name: string) => run(async () => {
    onChange(await changeCollection(collection.id, { remove: [key] }));
    return `No longer shared with ${name}.`;
  });
  const addPerson = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const person = await findPerson(email.trim());
      onChange(await changeCollection(collection.id, { add: [person.key] }));
      setEmail('');
      return `Shared with ${person.name}.`;
    });
  };

  return (
    <Dialog
      title={`Share "${collection.name}"`}
      onClose={onClose}
      closeOnBackdrop={!email}
      footer={<button type="button" onClick={onClose} className={PRIMARY_BUTTON}>Done</button>}
    >
      <p className="text-sm text-text-secondary mb-4">
        Readers can open and download every document in this collection, also those you add later, and
        ask {PRODUCT} about them. They cannot change, delete or share them.
      </p>

      <h4 className="text-sm font-medium text-text-primary mb-2">Who can read it</h4>
      {collection.readers.length === 0 ? (
        <p className="text-sm text-text-secondary mb-4">Only {collection.owner ?? 'you'}.</p>
      ) : (
        <ul className="space-y-1.5 mb-4">
          {collection.readers.map(r => (
            <li key={r.key} className="flex items-center gap-2 px-3 py-2 bg-bg-tertiary border border-border rounded-lg text-sm">
              <span className="flex-1 min-w-0 wrap-anywhere text-text-primary">{r.name}</span>
              {r.kind === 'group' && <span className="text-xs text-text-secondary">group</span>}
              <button
                type="button"
                disabled={busy}
                onClick={() => remove(r.key, r.name)}
                aria-label={`Stop sharing with ${r.name}`}
                className="max-md:min-h-11 max-md:px-2 text-xs text-text-secondary hover:text-error cursor-pointer disabled:opacity-50"
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}

      {options.can_share ? (
        <>
          <form onSubmit={addPerson} className="mb-4">
            <label htmlFor={`${id}-email`} className={FIELD_LABEL}>{HAS.ownAccounts ? 'Add a person by the e-mail address they sign in with' : 'Add a person by their e-mail address'}</label>
            <div className="flex gap-2">
              <input
                id={`${id}-email`}
                type="email"
                value={email}
                onChange={e => setEmail(e.target.value)}
                placeholder="name@example.org"
                autoComplete="off"
                className={`${TEXT_INPUT} flex-1 min-w-0`}
              />
              <button type="submit" disabled={busy || !email.includes('@')} className={PRIMARY_BUTTON}>Add</button>
            </div>
          </form>
          {(groups.length > 0 || (options.can_share_with_everyone && !has('everyone'))) && (
            <div className="mb-4">
              <p className={FIELD_LABEL}>Or add</p>
              <div className="flex flex-wrap gap-2">
                {groups.map(g => (
                  <button key={g.key} type="button" disabled={busy} onClick={() => add(g.key, g.name)} className={CHIP}>
                    {g.name}
                  </button>
                ))}
                {options.can_share_with_everyone && !has('everyone') && (
                  <button type="button" disabled={busy} onClick={() => add('everyone', 'everyone')} className={CHIP}>
                    Everyone on this {PRODUCT}
                  </button>
                )}
              </div>
            </div>
          )}
        </>
      ) : (
        <p className="text-sm text-text-secondary mb-4">
          Nobody can be added right now, because the accounts cannot be checked. Removing works.
        </p>
      )}

      {error && <ErrorNotice message={error} className="mb-3" />}
      <p role="status" className="text-sm text-text-primary">{said}</p>
      <p className="text-xs text-text-secondary mt-3">
        Whoever you remove cannot open or search the documents any more. Text that is already in their
        chats, and files they downloaded, stay with them.
      </p>
    </Dialog>
  );
}

const CHIP = 'px-3 py-1.5 border border-border rounded-lg text-sm text-text-primary hover:bg-bg-tertiary transition-colors cursor-pointer disabled:opacity-50';
