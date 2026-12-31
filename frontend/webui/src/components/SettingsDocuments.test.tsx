import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import type { Collection } from '../lib/api';
import { SettingsDocuments } from './SettingsDocuments';

const BEN = { key: 'u2', kind: 'person' as const, name: 'Ben B' };
const LIPIDS = { key: 'g1', kind: 'group' as const, name: 'Lipids' };

/** A small server: what the page sends changes what it reads next. */
function backend(over: { admin?: boolean; can_share?: boolean } = {}) {
  const state = {
    documents: [
      { document_id: 'doc_1', filename: 'blot.pdf', chunks: 3, status: 'embedded', upload_time: '2026-12-20T10:00:00Z' } as Record<string, unknown>,
      { document_id: 'doc_2', filename: 'gel.png', chunks: 0, status: 'stored', upload_time: '2026-12-19T10:00:00Z' } as Record<string, unknown>,
    ],
    collections: [
      { id: 'col_1', name: 'Protocols', documents: 0, readers: [BEN] },
      { id: 'col_2', name: 'Drafts', documents: 0, readers: [] },
    ] as Collection[],
    others: [{ id: 'col_9', name: 'Buffers', documents: 2, readers: [LIPIDS], owner: 'Ada L' }] as Collection[],
    sent: [] as [string, string, unknown][],
  };
  const all = () => [...state.collections, ...state.others];
  server.use(
    http.get('/api/documents', () => HttpResponse.json({ documents: state.documents, index_available: true })),
    http.get('/api/documents/shared', () => HttpResponse.json({
      documents: [{ document_id: 'doc_7', filename: 'recipes.docx', upload_time: '2026-12-01T10:00:00Z', owner: 'Ada L', collection: 'Buffers' }],
    })),
    http.get('/api/collections', () => HttpResponse.json({
      collections: state.collections, can_share: over.can_share ?? true, can_share_with_everyone: !!over.admin,
      groups: [{ key: 'g1', name: 'Lipids' }], ...(over.admin ? { others: state.others } : {}),
    })),
    http.post('/api/collections', async ({ request }) => {
      const { name } = await request.json() as { name: string };
      state.collections.push({ id: 'col_3', name, documents: 0, readers: [] });
      return HttpResponse.json(state.collections.at(-1));
    }),
    http.post('/api/collections/people', async ({ request }) => {
      const { email } = await request.json() as { email: string };
      return email === 'cat@lab.example' ? HttpResponse.json({ key: 'u3', name: 'Cat C' })
        : HttpResponse.json({ detail: { error: { message: 'Nobody here signs in with this address.' } } }, { status: 404 });
    }),
    http.patch('/api/collections/:id', async ({ request, params }) => {
      const body = await request.json() as { name?: string; add?: string[]; remove?: string[] };
      state.sent.push(['PATCH', String(params.id), body]);
      const c = all().find(x => x.id === params.id)!;
      const names: Record<string, Collection['readers'][number]> = { g1: LIPIDS, u3: { key: 'u3', kind: 'person', name: 'Cat C' }, everyone: { key: 'everyone', kind: 'everyone', name: 'Everyone' } };
      c.name = body.name ?? c.name;
      c.readers = [...c.readers.filter(r => !body.remove?.includes(r.key)), ...(body.add ?? []).map(k => names[k])];
      return HttpResponse.json(c);
    }),
    http.delete('/api/collections/:id', ({ params }) => {
      state.collections = state.collections.filter(c => c.id !== params.id);
      return HttpResponse.json({ deleted: true });
    }),
    http.put('/api/documents/:id/collection', async ({ request, params }) => {
      const body = await request.json() as { collection_id: string | null };
      state.sent.push(['PUT', String(params.id), body]);
      state.documents.find(d => d.document_id === params.id)!.collection_id = body.collection_id ?? undefined;
      return HttpResponse.json({});
    }),
    http.delete('/api/documents/:id', ({ params }) => {
      state.documents = state.documents.filter(d => d.document_id !== params.id);
      return HttpResponse.json({ deleted: true });
    }),
  );
  return state;
}

const open = async () => {
  render(<SettingsDocuments active />);
  await screen.findByText('blot.pdf');
  return userEvent.setup();
};

describe('SettingsDocuments', () => {
  it('asks the server only when it is looked at', async () => {
    let asked = 0;
    server.use(http.get('/api/documents', () => { asked += 1; return HttpResponse.json({ documents: [] }); }));
    const { rerender } = render(<SettingsDocuments active={false} />);
    await new Promise(r => setTimeout(r, 30));
    expect(asked).toBe(0);
    rerender(<SettingsDocuments active />);
    await screen.findByText('You have not uploaded any documents yet.');
    rerender(<SettingsDocuments active={false} />);
    rerender(<SettingsDocuments active />);
    expect(asked).toBe(1);
  });

  it('says so when it cannot load, and tries again', async () => {
    server.use(http.get('/api/collections', () => new HttpResponse(null, { status: 502 }), { once: true }));
    render(<SettingsDocuments active />);
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Nobody shares documents with you yet.')).toBeInTheDocument();
  });

  it('shows own and shared documents, with a download each', async () => {
    backend();
    await open();
    expect(screen.getByRole('link', { name: 'blot.pdf' })).toHaveAttribute('href', '/api/documents/doc_1/file');
    expect(screen.getByRole('link', { name: 'recipes.docx' })).toHaveAttribute('href', '/api/documents/doc_7/file');
    expect(screen.getByText('By Ada L, in "Buffers"')).toBeInTheDocument();
    expect(screen.getByText('Shared with Ben B')).toBeInTheDocument();
    expect(screen.queryByText('Shared by others (admin)')).not.toBeInTheDocument();
  });

  it('puts a document into a private collection at once, and asks before a shared one', async () => {
    const state = backend();
    const user = await open();
    const box = () => screen.getByRole('combobox', { name: 'Collection of blot.pdf' });
    await user.selectOptions(box(), 'Drafts');
    await waitFor(() => expect(state.sent).toEqual([['PUT', 'doc_1', { collection_id: 'col_2' }]]));
    await waitFor(() => expect(box()).toHaveValue('col_2'));

    await user.selectOptions(box(), 'Protocols (shared)');
    const dialog = await screen.findByRole('dialog', { name: 'Share blot.pdf?' });
    expect(dialog).toHaveTextContent('is shared with Ben B');
    expect(state.sent).toHaveLength(1);
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(box()).toHaveValue('col_2');
    await user.selectOptions(box(), 'Protocols (shared)');
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Share' }));
    await waitFor(() => expect(box()).toHaveValue('col_1'));
    await user.selectOptions(box(), 'No collection');
    await waitFor(() => expect(state.sent.at(-1)).toEqual(['PUT', 'doc_1', { collection_id: null }]));
  });

  it('shares with a person and a group, and takes one away', async () => {
    const state = backend();
    const user = await open();
    await user.click(screen.getByRole('button', { name: 'Sharing of Drafts' }));
    const dialog = await screen.findByRole('dialog', { name: 'Share "Drafts"' });
    const inside = within(dialog);
    expect(inside.getByText('Only you.')).toBeInTheDocument();
    expect(inside.queryByRole('button', { name: /everyone/i })).not.toBeInTheDocument();

    const field = inside.getByLabelText(/e-mail address/);
    await user.type(field, 'who@lab.example{Enter}');
    expect(await inside.findByRole('alert')).toHaveTextContent('Nobody here signs in with this address.');
    expect(state.sent).toEqual([]);
    await user.clear(field);
    await user.type(field, 'cat@lab.example{Enter}');
    expect(await inside.findByText('Shared with Cat C.')).toBeInTheDocument();
    expect(field).toHaveValue('');
    await user.click(inside.getByRole('button', { name: 'Lipids' }));
    await user.click(await inside.findByRole('button', { name: 'Stop sharing with Cat C' }));
    expect(await inside.findByText('No longer shared with Cat C.')).toBeInTheDocument();
    expect(state.sent.map(s => s[2])).toEqual([{ add: ['u3'] }, { add: ['g1'] }, { remove: ['u3'] }]);
    await user.click(inside.getByRole('button', { name: 'Done' }));
    expect(await screen.findByText('Shared with Lipids')).toBeInTheDocument();
  });

  it('lets readers be removed while the accounts cannot be checked', async () => {
    backend({ can_share: false });
    const user = await open();
    await user.click(screen.getByRole('button', { name: 'Sharing of Protocols' }));
    const inside = within(await screen.findByRole('dialog'));
    expect(inside.queryByLabelText(/e-mail address/)).not.toBeInTheDocument();
    await user.click(inside.getByRole('button', { name: 'Stop sharing with Ben B' }));
    expect(await inside.findByText('Only you.')).toBeInTheDocument();
  });

  it('creates, renames and deletes a collection, and deletes a document', async () => {
    const state = backend();
    const user = await open();
    await user.type(screen.getByLabelText('New collection'), 'Talks{Enter}');
    expect(await screen.findByText(/Collection "Talks" created/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Rename Talks' }));
    const field = within(await screen.findByRole('dialog')).getByLabelText('Name');
    await user.clear(field);
    await user.type(field, 'Posters{Enter}');
    expect(await screen.findByText('Renamed to "Posters".')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Delete Protocols' }));
    const ask = await screen.findByRole('alertdialog');
    expect(ask).toHaveTextContent('Its documents stay in your list. Nobody else can open or search them any more.');
    await user.click(within(ask).getByRole('button', { name: 'Delete collection' }));
    await waitFor(() => expect(state.collections.map(c => c.name)).toEqual(['Drafts', 'Posters']));
    await user.click(await screen.findByRole('button', { name: 'Delete gel.png' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete document' }));
    await waitFor(() => expect(screen.queryByRole('link', { name: 'gel.png' })).not.toBeInTheDocument());
  });

  it('lets an admin end what others share, and share with everyone', async () => {
    backend({ admin: true });
    const user = await open();
    expect(screen.getByText('By Ada L. Shared with Lipids')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rename Buffers' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sharing of Buffers' }));
    const inside = within(await screen.findByRole('dialog'));
    expect(inside.getByRole('button', { name: 'Everyone on this Munin' })).toBeInTheDocument();
    await user.click(inside.getByRole('button', { name: 'Stop sharing with Lipids' }));
    expect(await inside.findByText('Only Ada L.')).toBeInTheDocument();
  });

  it('finds a document in a long list by name', async () => {
    const state = backend();
    for (let i = 0; i < 40; i += 1) state.documents.push({ document_id: `doc_x${i}`, filename: `run-${i}.csv`, upload_time: '2026-11-01T00:00:00Z' });
    const user = await open();
    expect(screen.queryByText('run-39.csv')).not.toBeInTheDocument();
    await user.type(screen.getByRole('searchbox', { name: 'Search your documents by name' }), 'RUN-39');
    expect(screen.getByText('run-39.csv')).toBeInTheDocument();
    expect(screen.queryByText('blot.pdf')).not.toBeInTheDocument();
  });
});
