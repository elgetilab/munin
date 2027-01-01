import { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import {
  changeCollection, createCollection, deleteCollection, deleteDocument, documentFileUrl, fetchCollections,
  fetchDocuments, fetchSharedDocuments, fileDocument,
  type Collection, type Collections, type SharedDocument, type UploadedDocument,
} from '../lib/api';
import { ConfirmDialog } from './ui/ConfirmDialog';
import { Dialog } from './ui/Dialog';
import { ErrorNotice } from './ui/ErrorNotice';
import { ShareDialog } from './ShareDialog';
import { FIELD_LABEL, PRIMARY_BUTTON, SECTION_DIVIDER, SECTION_HEADING, SECTION_INTRO, TEXT_INPUT } from './settingsUi';
import { PRODUCT } from '../lib/product';

interface Data {
  documents: UploadedDocument[];
  indexAvailable: boolean;
  sharing: Collections;
  shared: SharedDocument[];
}

type Asking =
  | { what: 'share' | 'rename' | 'delete'; collection: Collection }
  | { what: 'delete document'; document: UploadedDocument }
  | { what: 'file'; document: UploadedDocument; into: Collection };

const PAGE = 25;
const ROW = 'px-3 py-2.5 bg-bg-tertiary border border-border rounded-lg text-sm';
const LINK = 'max-md:min-h-11 text-xs text-text-secondary hover:text-text-primary cursor-pointer disabled:opacity-50';

const day = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
};
const count = (n: number) => `${n} ${n === 1 ? 'document' : 'documents'}`;
const names = (c: Collection) => c.readers.map(r => (r.kind === 'everyone' ? 'everyone' : r.name)).join(', ');

function FileLink({ id, name }: { id: string; name: string }) {
  return (
    <a href={documentFileUrl(id)} download={name} className="text-text-primary underline-offset-2 hover:underline wrap-anywhere">
      {name}
    </a>
  );
}

/** A long list with a search field, a page at a time. */
function LongList<T>({ items, name, label, children }: {
  items: T[]; name: (item: T) => string; label: string; children: (item: T) => ReactNode;
}) {
  const [query, setQuery] = useState('');
  const [shown, setShown] = useState(PAGE);
  const found = query.trim() ? items.filter(i => name(i).toLowerCase().includes(query.trim().toLowerCase())) : items;
  return (
    <>
      {items.length > PAGE && (
        <input
          type="search"
          aria-label={label}
          placeholder={label}
          value={query}
          onChange={e => { setQuery(e.target.value); setShown(PAGE); }}
          className={`${TEXT_INPUT} mb-3`}
        />
      )}
      <ul className="space-y-1.5">{found.slice(0, shown).map(children)}</ul>
      {found.length === 0 && <p className="text-sm text-text-secondary">No document has this in its name.</p>}
      {found.length > shown && (
        <button type="button" onClick={() => setShown(s => s + PAGE)} className={`${LINK} mt-3`}>
          Show more ({found.length - shown} left)
        </button>
      )}
    </>
  );
}

/** Settings > Documents: the uploaded files, collections to share them, and what others share. */
export function SettingsDocuments({ active }: { active: boolean }) {
  const id = useId();
  const [data, setData] = useState<Data | null>(null);
  const [failed, setFailed] = useState(false);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [said, setSaid] = useState('');
  const headingRef = useRef<HTMLHeadingElement>(null);
  const started = useRef(false);

  const load = useCallback(async () => {
    try {
      const [mine, sharing, shared] = await Promise.all([fetchDocuments(), fetchCollections(), fetchSharedDocuments()]);
      setData({ documents: mine.documents, indexAvailable: mine.index_available !== false, sharing, shared: shared.documents });
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);
  // Every panel is mounted with the page. This list costs the server something, so only when it is looked at.
  useEffect(() => {
    if (!active || started.current) return;
    started.current = true;
    void load();
  }, [active, load]);

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setError('');
    setSaid('');
    try {
      const text = await work();
      await load();
      setSaid(text);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong. Please try again.');
      await load();       // somebody else may have changed it
    } finally {
      setBusy(false);
      setAsking(null);
    }
  };
  const create = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const made = await createCollection(name);
      setName('');
      return `Collection "${made.name}" created. Only you can read it until you share it.`;
    });
  };
  const put = (doc: UploadedDocument, into: Collection | null) => run(async () => {
    await fileDocument(doc.document_id, into?.id ?? null);
    return into ? `${doc.filename} is in "${into.name}".` : `${doc.filename} is in no collection. Only you can read it.`;
  });
  const choose = (doc: UploadedDocument, value: string) => {
    const into = data?.sharing.collections.find(c => c.id === value) ?? null;
    if (into && into.readers.length > 0) setAsking({ what: 'file', document: doc, into });
    else void put(doc, into);
  };
  const changed = (c: Collection) => setData(d => {
    if (!d) return d;
    const swap = (list: Collection[]) => list.map(x => (x.id === c.id ? c : x));
    return { ...d, sharing: { ...d.sharing, collections: swap(d.sharing.collections), others: d.sharing.others && swap(d.sharing.others) } };
  });

  if (failed && !data) {
    return <ErrorNotice message="Could not load your documents." onRetry={() => { setFailed(false); void load(); }} />;
  }
  if (!data) return <p className="text-sm text-text-secondary">Loading…</p>;

  const { sharing } = data;
  const collectionRow = (c: Collection) => (
    <li key={c.id} className={ROW}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-medium text-text-primary flex-1 min-w-0 wrap-anywhere">{c.name}</span>
        <span className="text-xs text-text-secondary">{count(c.documents)}</span>
      </div>
      <p className="text-xs text-text-secondary mt-0.5 wrap-anywhere">
        {c.owner && `By ${c.owner}. `}{c.readers.length ? `Shared with ${names(c)}` : 'Not shared'}
      </p>
      <div className="flex gap-4 mt-2">
        <button type="button" disabled={busy} className={LINK} aria-label={`Sharing of ${c.name}`} onClick={() => setAsking({ what: 'share', collection: c })}>
          {c.readers.length ? 'Change sharing' : 'Share'}
        </button>
        {!c.owner && (
          <button type="button" disabled={busy} className={LINK} aria-label={`Rename ${c.name}`} onClick={() => setAsking({ what: 'rename', collection: c })}>Rename</button>
        )}
        <button type="button" disabled={busy} className={`${LINK} hover:text-error`} aria-label={`Delete ${c.name}`} onClick={() => setAsking({ what: 'delete', collection: c })}>Delete</button>
      </div>
    </li>
  );

  return (
    <>
      {error && <ErrorNotice message={error} onDismiss={() => setError('')} className="mb-4" />}
      <p role="status" className={said ? 'text-sm text-text-primary mb-4 wrap-anywhere' : 'sr-only'}>{said}</p>

      <section aria-labelledby={`${id}-mine`}>
        <h3 id={`${id}-mine`} ref={headingRef} tabIndex={-1} className={SECTION_HEADING}>Your documents</h3>
        <p className={SECTION_INTRO}>
          The files you uploaded in chats. Only you can read them, unless you put them into a collection and share it.
        </p>
        {!data.indexAvailable && (
          <p className="text-sm text-warning mb-3">The search index does not answer, so this list may not be complete.</p>
        )}
        {data.documents.length === 0 ? (
          <p className="text-sm text-text-secondary">You have not uploaded any documents yet.</p>
        ) : (
          <LongList items={data.documents} name={d => d.filename ?? ''} label="Search your documents by name">
            {d => (
              <li key={d.document_id} className={ROW}>
                <div className="flex flex-wrap items-baseline gap-x-3">
                  <span className="flex-1 min-w-0"><FileLink id={d.document_id} name={d.filename || d.document_id} /></span>
                  <span className="text-xs text-text-secondary">{day(d.upload_time ?? '')}</span>
                </div>
                {d.note && <p className="text-xs text-text-secondary mt-0.5">{d.note}</p>}
                <div className="flex items-center gap-4 mt-2">
                  {sharing.collections.length > 0 && (
                    <select
                      aria-label={`Collection of ${d.filename}`}
                      disabled={busy}
                      value={d.collection_id ?? ''}
                      onChange={e => choose(d, e.target.value)}
                      className="min-w-0 max-w-[70%] px-2 py-1 bg-bg-secondary border border-border rounded text-xs text-text-primary cursor-pointer disabled:opacity-50"
                    >
                      <option value="">No collection</option>
                      {sharing.collections.map(c => (
                        <option key={c.id} value={c.id}>{c.name}{c.readers.length ? ' (shared)' : ''}</option>
                      ))}
                    </select>
                  )}
                  <button type="button" disabled={busy} className={`${LINK} hover:text-error`} aria-label={`Delete ${d.filename}`} onClick={() => setAsking({ what: 'delete document', document: d })}>Delete</button>
                </div>
              </li>
            )}
          </LongList>
        )}
      </section>

      <hr className={SECTION_DIVIDER} />
      <section aria-labelledby={`${id}-collections`}>
        <h3 id={`${id}-collections`} className={SECTION_HEADING}>Your collections</h3>
        <p className={SECTION_INTRO}>
          A collection is a set of your documents that you share together, with single people or with your groups.
        </p>
        <ul className="space-y-1.5 mb-4">{sharing.collections.map(collectionRow)}</ul>
        <form onSubmit={create}>
          <label htmlFor={`${id}-new`} className={FIELD_LABEL}>New collection</label>
          <div className="flex gap-2">
            <input id={`${id}-new`} value={name} maxLength={200} onChange={e => setName(e.target.value)} placeholder="e.g. Lab protocols" className={`${TEXT_INPUT} flex-1 min-w-0`} />
            <button type="submit" disabled={busy || !name.trim()} className={PRIMARY_BUTTON}>Create</button>
          </div>
        </form>
      </section>

      <hr className={SECTION_DIVIDER} />
      <section aria-labelledby={`${id}-shared`}>
        <h3 id={`${id}-shared`} className={SECTION_HEADING}>Shared with you</h3>
        <p className={SECTION_INTRO}>
          {PRODUCT} finds these in its document search and says whose they are. A chat that has used one is
          answered only by {PRODUCT}'s own model, so it waits while that model is down.
        </p>
        {data.shared.length === 0 ? (
          <p className="text-sm text-text-secondary">Nobody shares documents with you yet.</p>
        ) : (
          <LongList items={data.shared} name={d => `${d.filename} ${d.owner} ${d.collection}`} label="Search shared documents">
            {d => (
              <li key={d.document_id} className={ROW}>
                <FileLink id={d.document_id} name={d.filename} />
                <p className="text-xs text-text-secondary mt-0.5 wrap-anywhere">By {d.owner}, in "{d.collection}"</p>
              </li>
            )}
          </LongList>
        )}
      </section>

      {sharing.others && sharing.others.length > 0 && (
        <>
          <hr className={SECTION_DIVIDER} />
          <section aria-labelledby={`${id}-others`}>
            <h3 id={`${id}-others`} className={SECTION_HEADING}>Shared by others (admin)</h3>
            <p className={SECTION_INTRO}>What people here share with each other. As an admin you can change or end it.</p>
            <ul className="space-y-1.5">{sharing.others.map(collectionRow)}</ul>
          </section>
        </>
      )}

      {asking?.what === 'share' && (
        <ShareDialog
          collection={[...sharing.collections, ...(sharing.others ?? [])].find(c => c.id === asking.collection.id) ?? asking.collection}
          options={sharing}
          onChange={changed}
          onClose={() => { setAsking(null); void load(); }}
        />
      )}
      {asking?.what === 'rename' && (
        <RenameDialog
          collection={asking.collection}
          busy={busy}
          onClose={() => setAsking(null)}
          onRename={to => run(async () => `Renamed to "${(await changeCollection(asking.collection.id, { name: to })).name}".`)}
        />
      )}
      {asking?.what === 'delete' && (
        <ConfirmDialog
          title={`Delete the collection "${asking.collection.name}"?`}
          confirmLabel="Delete collection"
          onCancel={() => setAsking(null)}
          returnFocusRef={headingRef}
          onConfirm={() => run(async () => {
            await deleteCollection(asking.collection.id);
            return `Collection "${asking.collection.name}" deleted.`;
          })}
        >
          Its documents stay{asking.collection.owner ? ` with ${asking.collection.owner}` : ' in your list'}.
          {asking.collection.readers.length > 0 && ' Nobody else can open or search them any more.'}
        </ConfirmDialog>
      )}
      {asking?.what === 'delete document' && (
        <ConfirmDialog
          title={`Delete ${asking.document.filename}?`}
          confirmLabel="Delete document"
          onCancel={() => setAsking(null)}
          returnFocusRef={headingRef}
          onConfirm={() => run(async () => {
            await deleteDocument(asking.document.document_id);
            return `${asking.document.filename} deleted.`;
          })}
        >
          {PRODUCT} can no longer read or search it, for you and for everyone you share it with. It cannot be brought back.
        </ConfirmDialog>
      )}
      {asking?.what === 'file' && (
        <Dialog
          title={`Share ${asking.document.filename}?`}
          onClose={() => setAsking(null)}
          footer={(
            <>
              <button type="button" onClick={() => setAsking(null)} className="px-3 py-1.5 text-sm text-text-secondary hover:text-text-primary cursor-pointer">Cancel</button>
              <button type="button" disabled={busy} onClick={() => put(asking.document, asking.into)} className={PRIMARY_BUTTON}>Share</button>
            </>
          )}
        >
          <p className="text-sm text-text-secondary wrap-anywhere">
            "{asking.into.name}" is shared with {names(asking.into)}. They will be able to open this document at once.
          </p>
        </Dialog>
      )}
    </>
  );
}

function RenameDialog({ collection, busy, onRename, onClose }: {
  collection: Collection; busy: boolean; onRename: (name: string) => void; onClose: () => void;
}) {
  const id = useId();
  const [name, setName] = useState(collection.name);
  return (
    <Dialog
      title="Rename collection"
      onClose={onClose}
      closeOnBackdrop={name === collection.name}
      footer={(
        <>
          <button type="button" onClick={onClose} className="px-3 py-1.5 text-sm text-text-secondary hover:text-text-primary cursor-pointer">Cancel</button>
          <button type="submit" form={`${id}-form`} disabled={busy || !name.trim()} className={PRIMARY_BUTTON}>Rename</button>
        </>
      )}
    >
      <form id={`${id}-form`} onSubmit={e => { e.preventDefault(); onRename(name); }}>
        <label htmlFor={`${id}-name`} className={FIELD_LABEL}>Name</label>
        <input id={`${id}-name`} value={name} maxLength={200} onChange={e => setName(e.target.value)} className={TEXT_INPUT} />
      </form>
    </Dialog>
  );
}
