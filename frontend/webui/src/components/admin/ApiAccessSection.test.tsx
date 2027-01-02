import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/msw-server';
import { mockApiAccess } from '../../test/msw-handlers';
import { UsersTab } from './UsersTab';
import { ApiAccessSection } from './ApiAccessSection';
import { parseTokens } from './tokenAmounts';

type User = ReturnType<typeof userEvent.setup>;

async function openAda(user: User) {
  render(<UsersTab />);
  await screen.findByText('Ada');
  const row = screen.getByText('Ada').closest('tr') as HTMLElement;
  await user.click(within(row).getByRole('button', { name: 'Edit' }));
  return screen.findByRole('region', { name: 'API access' });
}

describe('API access in the user dialog', () => {
  it('shows status, usage against the limit, and the API column', async () => {
    const user = userEvent.setup();
    const section = await openAda(user);
    expect(await within(section).findByRole('switch', { name: 'API keys work' })).toHaveAttribute('aria-checked', 'true');
    expect(within(section).getByText('500K of 2M weighted tokens')).toBeInTheDocument();
    expect(within(section).getByRole('progressbar', { name: /API tokens used/ })).toHaveAttribute('aria-valuenow', '25');
    // the raw split under the bar, and how it is weighted
    expect(within(section).getByText(/Input 3M \(counted at 0\.1\) \+ output 200K/)).toHaveTextContent(
      'input tokens count at a tenth, because repeated context is cached');
    // the table column: Ada's weighted use, Grace paused, Alan none
    const table = screen.getByRole('table');
    expect(within(table).getByText('500K / 2M')).toHaveAttribute('title', 'Weighted tokens. Input 3M + output 200K');
    expect(within(table).getByText('Paused')).toBeInTheDocument();
  });

  it('pauses with a reason and shows the paused state', async () => {
    const user = userEvent.setup();
    let sent: Record<string, unknown> | null = null;
    server.use(http.put('/api/admin/api-access/:key', async ({ request, params }) => {
      sent = await request.json() as Record<string, unknown>;
      expect(params.key).toBe('u1');
      return HttpResponse.json(mockApiAccess({ disabled: true, ledger: [
        { kind: 'disable', tokens: null, month: '2026-12', reason: 'misuse', by: 'admin@example.org', at: '2026-12-21T10:00:00+00:00' },
      ] }));
    }));
    const section = await openAda(user);
    await user.type(await within(section).findByLabelText(/Reason/), 'misuse');
    await user.click(within(section).getByRole('switch', { name: 'API keys work' }));
    await waitFor(() => expect(within(section).getByRole('switch', { name: 'API keys work' })).toHaveAttribute('aria-checked', 'false'));
    expect(sent).toEqual({ disabled: true, reason: 'misuse' });
    expect(within(section).getByText(/kept but refused/)).toBeInTheDocument();
    expect(within(section).getByText('Paused API access')).toBeInTheDocument();
    expect(within(section).getByLabelText(/Reason/)).toHaveValue('');
  });

  it('shows the switch of each key and changes it', async () => {
    const user = userEvent.setup();
    const keys = (on: boolean) => [
      { id: 'k1', key_prefix: 'sk-munin-abc', name: 'laptop', created_at: '', last_used_at: null, own_model_only: on },
      { id: 'k2', key_prefix: 'sk-munin-def', name: '', created_at: '', last_used_at: null, own_model_only: true },
    ];
    let sent: unknown;
    server.use(
      http.get('/api/admin/api-access/:key', () => HttpResponse.json(mockApiAccess({ keys: keys(false) }))),
      http.patch('/api/admin/api-access/:key/keys/:id', async ({ request, params }) => {
        sent = [params.key, params.id, await request.json()];
        return HttpResponse.json(mockApiAccess({ keys: keys(true), ledger: [
          { kind: 'own_model', tokens: null, month: '2026-12', reason: 'sk-munin-abc: on', by: 'admin@example.org', at: '2026-12-21T10:00:00+00:00' },
        ] }));
      }));
    const section = await openAda(user);
    const laptop = await within(section).findByRole('switch', { name: "Only Munin's own model for laptop" });
    expect(laptop).toHaveAttribute('aria-checked', 'false');
    expect(within(section).getByRole('switch', { name: "Only Munin's own model for Untitled" })).toHaveAttribute('aria-checked', 'true');
    await user.click(laptop);
    await waitFor(() => expect(laptop).toHaveAttribute('aria-checked', 'true'));
    expect(sent).toEqual(['u1', 'k1', { own_model_only: true }]);
    expect(within(section).getByText(`Changed "Only Munin's own model" of a key`)).toBeInTheDocument();
  });

  it('grants free tokens written as 1.5M', async () => {
    const user = userEvent.setup();
    let sent: Record<string, unknown> | null = null;
    server.use(http.post('/api/admin/api-access/:key/grant', async ({ request }) => {
      sent = await request.json() as Record<string, unknown>;
      return HttpResponse.json(mockApiAccess({ granted: 1500000, limit: 3500000 }));
    }));
    const section = await openAda(user);
    const input = await within(section).findByLabelText(/Free tokens/);
    expect(within(section).getByRole('button', { name: 'Grant' })).toBeDisabled();
    await user.type(input, '1.5M');
    await user.click(within(section).getByRole('button', { name: 'Grant 1.5M' }));
    await waitFor(() => expect(within(section).getByText('500K of 3.5M weighted tokens')).toBeInTheDocument());
    expect(sent).toEqual({ tokens: 1500000 });
    expect(within(section).getByText('· includes 1.5M free')).toBeInTheDocument();
    expect(input).toHaveValue('');
  });

  it('resets usage after a confirm', async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    server.use(http.post('/api/admin/api-access/:key/reset', () =>
      HttpResponse.json(mockApiAccess({ used: 0, tokens_input: 0, tokens_output: 0, remaining: 2000000, reset_at: '2026-12-21T10:00:00+00:00' }))));
    const section = await openAda(user);
    await user.click(await within(section).findByRole('button', { name: 'Reset usage to 0' }));
    expect(confirm).toHaveBeenCalled();
    await waitFor(() => expect(within(section).getByText('0 of 2M weighted tokens')).toBeInTheDocument());
    expect(within(section).getByText(/Input 0 \(counted at 0\.1\) \+ output 0/)).toBeInTheDocument();
    expect(within(section).getByText(/since the reset on/)).toBeInTheDocument();
    confirm.mockRestore();
  });

  it('sets a custom limit, then no limit', async () => {
    const user = userEvent.setup();
    const bodies: Record<string, unknown>[] = [];
    server.use(http.put('/api/admin/api-access/:key', async ({ request }) => {
      const b = await request.json() as Record<string, unknown>;
      bodies.push(b);
      return HttpResponse.json(b.limit_mode === 'custom'
        ? mockApiAccess({ limit_mode: 'custom', base_limit: 5000000, limit: 5000000 })
        : mockApiAccess({ limit_mode: 'unlimited', unlimited: true, base_limit: null, limit: null, remaining: null }));
    }));
    const section = await openAda(user);
    const save = await within(section).findByRole('button', { name: 'Save limit and note' });
    expect(save).toBeDisabled();
    await user.selectOptions(within(section).getByLabelText('Monthly limit'), 'custom');
    expect(save).toBeDisabled(); // no number yet
    await user.type(within(section).getByLabelText('Tokens per month'), '5M');
    await user.click(save);
    await waitFor(() => expect(within(section).getByText('500K of 5M weighted tokens')).toBeInTheDocument());
    expect(bodies[0]).toEqual({ limit_mode: 'custom', limit: 5000000, note: '' });

    await user.selectOptions(within(section).getByLabelText('Monthly limit'), 'unlimited');
    await user.click(save);
    await waitFor(() => expect(within(section).getByText('· no limit')).toBeInTheDocument());
    expect(within(section).queryByRole('progressbar')).not.toBeInTheDocument();
    expect(bodies[1]).toEqual({ limit_mode: 'unlimited', note: '' });
  });

  it('shows the server error and keeps the state', async () => {
    const user = userEvent.setup();
    server.use(http.post('/api/admin/api-access/:key/grant', () =>
      HttpResponse.json({ error: { code: 'forbidden', message: 'Admin access required.' } }, { status: 403 })));
    const section = await openAda(user);
    await user.type(await within(section).findByLabelText(/Free tokens/), '1000');
    await user.click(within(section).getByRole('button', { name: 'Grant 1K' }));
    expect(await within(section).findByRole('alert')).toHaveTextContent('Admin access required.');
    expect(within(section).getByText('500K of 2M weighted tokens')).toBeInTheDocument();
  });

  it('offers a retry when it cannot load', async () => {
    let fail = true;
    server.use(http.get('/api/admin/api-access/:key', () => fail
      ? new HttpResponse(null, { status: 500 })
      : HttpResponse.json(mockApiAccess())));
    const user = userEvent.setup();
    render(<ApiAccessSection userKey="u1" />);
    expect(await screen.findByText(/Could not load API access/)).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole('button', { name: /retry|try again/i }));
    expect(await screen.findByText('500K of 2M weighted tokens')).toBeInTheDocument();
  });
});

describe('parseTokens', () => {
  it.each([
    ['500000', 500000], ['500k', 500000], ['1.5M', 1500000], ['2 000 000', 2000000], ['1,000', 1000],
    ['', null], ['0', null], ['-5', null], ['abc', null], ['1.5x', null],
  ])('%s -> %s', (text, n) => expect(parseTokens(text)).toBe(n));
});
