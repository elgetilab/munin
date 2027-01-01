import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { _resetUserStoreForTests, useUserStore } from '../../stores/userStore';
import type { UserProfile } from '../../lib/api';
import { UsersTab } from './UsersTab';

type User = ReturnType<typeof userEvent.setup>;

const BLOCK = { blocked: true, reason: 'left the group', by: 'admin@example.org', at: '2026-12-31T10:00:00+00:00' };

// A gateway that keeps the blocks, so a re-read answers what a change left.
function mockGateway(initial: Record<string, typeof BLOCK> = {}, waiting: string[] = []) {
  const users = { ...initial };
  const puts: { key: string; body: Record<string, unknown> }[] = [];
  server.use(
    http.get('/api/admin/user-blocks', () => HttpResponse.json({ users })),
    http.put('/api/admin/user-blocks/:key', async ({ request, params }) => {
      const key = String(params.key);
      const body = await request.json() as Record<string, unknown>;
      puts.push({ key, body });
      const entry = { ...BLOCK, blocked: !!body.blocked, reason: (body.reason as string) ?? '' };
      if (entry.blocked) users[key] = entry;
      else delete users[key];
      return HttpResponse.json({ user_key: key, ...entry, confirmed: waiting.length === 0, waiting });
    }),
  );
  return puts;
}

function rowOf(name: string): HTMLElement {
  return screen.getByText(name).closest('tr') as HTMLElement;
}

async function openUser(user: User, name = 'Ada') {
  render(<UsersTab />);
  await screen.findByText(name);
  await user.click(within(rowOf(name)).getByRole('button', { name: 'Edit' }));
  return screen.findByRole('region', { name: 'Access to Munin' });
}

beforeEach(() => _resetUserStoreForTests());

describe('Blocking a user', () => {
  it('says what happens, sends the reason, and marks the user', async () => {
    const user = userEvent.setup();
    const puts = mockGateway();
    const section = await openUser(user);
    expect(await within(section).findByText('Not blocked')).toBeInTheDocument();
    expect(within(rowOf('Ada')).queryByText('Blocked')).not.toBeInTheDocument();

    await user.click(within(section).getByRole('button', { name: 'Block access' }));
    const ask = screen.getByRole('alertdialog', { name: 'Block Ada Lovelace?' });
    for (const text of [/signed out everywhere/, /Running answers and Deep Research stop/, /Cluster jobs that already run go on/, /Nothing is deleted.*stay shared/]) {
      expect(ask).toHaveAccessibleDescription(text);
    }
    expect(puts).toEqual([]);

    await user.type(within(ask).getByLabelText(/Reason/), '  left the group ');
    await user.click(within(ask).getByRole('button', { name: 'Block access' }));

    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(puts).toEqual([{ key: 'u1', body: { blocked: true, reason: 'left the group' } }]);
    expect(within(section).getByText(/^Blocked on 31 Dec 2026, .* by admin@example\.org$/)).toBeInTheDocument();
    expect(within(section).getByText('Reason: left the group')).toBeInTheDocument();
    expect(within(section).getByRole('status')).toHaveTextContent(/^Access is closed\.$/);
    expect(within(section).getByRole('button', { name: 'Unblock' })).toHaveFocus();
    const mark = within(rowOf('Ada')).getByText('Blocked');
    expect(mark).toHaveAttribute('title', expect.stringContaining('by admin@example.org. left the group'));
    expect(within(rowOf('Grace')).queryByText('Blocked')).not.toBeInTheDocument();
  });

  it.each([
    [['backend'], 'Access is closed. Munin is still stopping running work.'],
    [['standby backend'], 'Access is closed. One part of Munin has not answered yet and will be told as soon as it does.'],
    [['munin-auth'], 'Access is closed. One part of Munin has not answered yet and will be told as soon as it does.'],
  ])('says what is still open after a block when %j has not confirmed', async (waiting, text) => {
    const user = userEvent.setup();
    mockGateway({}, waiting);
    const section = await openUser(user);
    await user.click(await within(section).findByRole('button', { name: 'Block access' }));
    await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Block access' }));
    await waitFor(() => expect(within(section).getByRole('status')).toHaveTextContent(text));
  });

  it.each([
    [['munin-auth'], 'Access is open again. It can take a moment until signing in works.'],
    [['standby backend'], 'Access is open again. One part of Munin has not answered yet and will be told as soon as it does.'],
  ])('says what is still open after an unblock when %j has not confirmed', async (waiting, text) => {
    const user = userEvent.setup();
    mockGateway({ u1: BLOCK }, waiting);
    const section = await openUser(user);
    await user.click(await within(section).findByRole('button', { name: 'Unblock' }));
    await waitFor(() => expect(within(section).getByRole('status')).toHaveTextContent(text));
  });

  it('changes nothing on Cancel or Escape', async () => {
    const user = userEvent.setup();
    const puts = mockGateway();
    const section = await openUser(user);
    const button = await within(section).findByRole('button', { name: 'Block access' });
    await user.click(button);
    await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    expect(button).toHaveFocus();
    await user.click(button);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    // Escape closed the question only.
    expect(section).toBeInTheDocument();
    expect(puts).toEqual([]);
  });

  it('unblocks, and takes the mark away', async () => {
    const user = userEvent.setup();
    const puts = mockGateway({ u1: BLOCK });
    const section = await openUser(user);
    expect(await within(rowOf('Ada')).findByText('Blocked')).toBeInTheDocument();
    await user.click(within(section).getByRole('button', { name: 'Unblock' }));
    expect(await within(section).findByText('Not blocked')).toBeInTheDocument();
    expect(puts).toEqual([{ key: 'u1', body: { blocked: false } }]);
    expect(within(section).getByRole('status')).toHaveTextContent('Access is open again.');
    expect(within(rowOf('Ada')).queryByText('Blocked')).not.toBeInTheDocument();
  });

  it('keeps the question and the reason when the server refuses', async () => {
    const user = userEvent.setup();
    server.use(http.put('/api/admin/user-blocks/:key', () => HttpResponse.json(
      { error: { code: 'cannot_block_yourself', message: 'You cannot block yourself.' } }, { status: 409 })));
    const section = await openUser(user);
    await user.click(await within(section).findByRole('button', { name: 'Block access' }));
    const ask = screen.getByRole('alertdialog');
    await user.type(within(ask).getByLabelText(/Reason/), 'test');
    await user.click(within(ask).getByRole('button', { name: 'Block access' }));
    expect(await within(ask).findByRole('alert')).toHaveTextContent('You cannot block yourself.');
    expect(within(ask).getByLabelText(/Reason/)).toHaveValue('test');
    expect(within(section).getByText('Not blocked')).toBeInTheDocument();
  });

  it.each([
    ['the account key', { user: 'u1', email: 'other@test.com' }, 'Ada', 'Grace'],
    ['the address, without a key', { email: 'grace@test.com' }, 'Grace', 'Ada'],
  ])('is not offered for oneself, by %s', async (_, me, mine, other) => {
    const user = userEvent.setup();
    act(() => useUserStore.getState().setUserProfile(me as UserProfile));
    render(<UsersTab />);
    await screen.findByText(mine);
    await user.click(within(rowOf(mine)).getByRole('button', { name: 'Edit' }));
    expect(await screen.findByRole('region', { name: 'API access' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Access to Munin' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(within(rowOf(other)).getByRole('button', { name: 'Edit' }));
    expect(await screen.findByRole('region', { name: 'Access to Munin' })).toBeInTheDocument();
  });

  it('offers neither button while the state is unknown, and a retry', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/admin/user-blocks', () => new HttpResponse(null, { status: 503 })));
    const section = await openUser(user);
    expect(await within(section).findByText(/Could not load whether this user is blocked/)).toBeInTheDocument();
    expect(within(section).queryByRole('button', { name: /block/i })).not.toBeInTheDocument();
    mockGateway({ u1: BLOCK });
    await user.click(within(section).getByRole('button', { name: 'Retry' }));
    expect(await within(section).findByRole('button', { name: 'Unblock' })).toBeInTheDocument();
  });
});
