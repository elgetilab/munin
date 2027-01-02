import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { Settings } from './Settings';
import type { UserProfile } from '../lib/api';
import { useUiStore, _resetUiStoreForTests } from '../stores/uiStore';
import { useUserStore, _resetUserStoreForTests } from '../stores/userStore';
import { settingsTabFromHash } from '../lib/settingsTabs';

// Settings is five tabs (General, Personalization, Documents, API & tools, Credit). Every
// panel stays mounted, so each read starts on open and one failing read must not
// take the others down with it. Tests pick the tab they look at first.

const PROFILE: UserProfile = {
  email: 'test@test.com', name: 'Test User', full_name: 'Test User',
  nickname: 'tester', avatar: '',
} as UserProfile;

function renderSettings() {
  return render(<Settings profile={PROFILE} onUpdate={vi.fn()} />);
}

type User = ReturnType<typeof userEvent.setup>;
const openTab = (user: User, name: string | RegExp) => user.click(screen.getByRole('tab', { name }));

describe('Settings', () => {
  beforeEach(() => { _resetUiStoreForTests(); _resetUserStoreForTests(); });

  it('renders the account section from the profile prop', async () => {
    renderSettings();
    expect(screen.getByText('Settings')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByDisplayValue('Test User')).toBeInTheDocument());
  });

  it('lists the API keys returned by the server', async () => {
    const user = userEvent.setup();
    renderSettings();
    await openTab(user, 'API & tools');
    await waitFor(() => expect(screen.getByText(/sk-munin-abc/)).toBeInTheDocument());
    expect(screen.getByText('laptop')).toBeInTheDocument();
  });

  describe('only the own model, per key', () => {
    const NAME = "Only Munin's own model for laptop";

    it('is off for a key, names the hosted model, and stores the change', async () => {
      const user = userEvent.setup();
      let sent: unknown;
      server.use(
        http.get('/api/system', () => HttpResponse.json({ fallback: { display: 'Claude Haiku 5.5' } })),
        http.patch('/api/keys/:id', async ({ request, params }) => {
          sent = [params.id, await request.json()];
          return HttpResponse.json({ id: 'k1', own_model_only: true });
        }));
      renderSettings();
      await openTab(user, 'API & tools');
      const toggle = await screen.findByRole('switch', { name: NAME });
      expect(toggle).toHaveAttribute('aria-checked', 'false');
      await waitFor(() => expect(toggle).toHaveAccessibleDescription(
        "When Munin's own model is off, requests with this key are refused and not sent to Claude Haiku 5.5."));
      await user.click(toggle);
      await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'));
      expect(sent).toEqual(['k1', { own_model_only: true }]);
    });

    it('stays as it was when the change is not stored', async () => {
      const user = userEvent.setup();
      server.use(http.patch('/api/keys/:id', () => new HttpResponse(null, { status: 500 })));
      renderSettings();
      await openTab(user, 'API & tools');
      const toggle = await screen.findByRole('switch', { name: NAME });
      expect(toggle).toHaveAccessibleDescription(/not sent to the hosted model\.$/);
      await user.click(toggle);
      expect(await screen.findByText(/Could not change the key, so it works as before/)).toBeInTheDocument();
      expect(toggle).toHaveAttribute('aria-checked', 'false');
      expect(toggle).toBeEnabled();
    });

    it('is not shown for a gateway that does not know it', async () => {
      const user = userEvent.setup();
      server.use(http.get('/api/keys', () => HttpResponse.json({ keys: [
        { id: 'k1', key_prefix: 'sk-munin-abc', name: 'laptop', created_at: '2026-12-01T00:00:00Z', last_used_at: null, revoked: false }] })));
      renderSettings();
      await openTab(user, 'API & tools');
      expect(await screen.findByText('laptop')).toBeInTheDocument();
      expect(screen.queryByRole('switch')).not.toBeInTheDocument();
    });
  });

  it('still renders when the key list fails to load', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/keys', () => new HttpResponse(null, { status: 500 })));
    renderSettings();
    await openTab(user, 'API & tools');
    // The failure stays in the key list; the rest of the page must survive.
    expect(await screen.findByText('Could not load your API keys.')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Your keys' })).toBeInTheDocument();
    await openTab(user, 'Personalization');
    expect(screen.getByRole('heading', { name: 'How Munin works with you' })).toBeInTheDocument();
  });

  it('still renders when the Munin profile has never been created', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/profile', () => new HttpResponse(null, { status: 404 })));
    renderSettings();
    await openTab(user, 'Personalization');
    await waitFor(() => expect(screen.getByLabelText('About you')).toBeEnabled());
    await openTab(user, 'API & tools');
    expect(screen.getByRole('heading', { name: 'Your keys' })).toBeInTheDocument();
  });

  it('closes from a labelled Back to chat control', async () => {
    const user = userEvent.setup();
    useUiStore.setState({ showSettings: true });
    renderSettings();
    await user.click(screen.getByRole('button', { name: 'Back to chat' }));
    expect(useUiStore.getState().showSettings).toBe(false);
  });

  it('opens on General, Appearance first, then Account', () => {
    renderSettings();
    const panel = screen.getByRole('tabpanel', { name: 'General' });
    const headings = within(panel).getAllByRole('heading').map(h => h.textContent);
    expect(headings.slice(0, 2)).toEqual(['Appearance', 'Account']);
  });

  it('explains the profile in plain words', async () => {
    const user = userEvent.setup();
    renderSettings();
    await openTab(user, 'Personalization');
    expect(screen.getByText(/Munin reads this at the start of every chat/)).toBeInTheDocument();
    expect(screen.queryByText(/injected/)).not.toBeInTheDocument();
  });

  // The mode chip sets the mode now, and only one persona exists.
  it('has no Default persona field, and one Save on each tab with personal data', async () => {
    const user = userEvent.setup();
    useUserStore.setState({ personas: [{ id: 'chat', name: 'Chat' }] } as never);
    renderSettings();
    expect(screen.queryByLabelText('Default persona')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Save' })).toHaveLength(1);
    await openTab(user, 'Personalization');
    expect(screen.getAllByRole('button', { name: 'Save' })).toHaveLength(1);
    await openTab(user, 'API & tools');
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
  });

  describe('tabs', () => {
    it('are ARIA tabs with one panel showing', () => {
      renderSettings();
      const tabs = within(screen.getByRole('tablist', { name: 'Settings sections' })).getAllByRole('tab');
      expect(tabs.map(t => t.textContent)).toEqual(['General', 'Personalization', 'Documents', 'API & tools', 'Credit']);
      expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
      expect(tabs.map(t => t.tabIndex)).toEqual([0, -1, -1, -1, -1]);
      expect(screen.getAllByRole('tabpanel')).toHaveLength(1);
      expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', tabs[0].id);
    });

    it('moves with the arrow keys, Home and End, wrapping at the ends', async () => {
      const user = userEvent.setup();
      renderSettings();
      const tab = (name: string) => screen.getByRole('tab', { name });
      tab('General').focus();
      await user.keyboard('{ArrowRight}');
      expect(tab('Personalization')).toHaveFocus();
      expect(tab('Personalization')).toHaveAttribute('aria-selected', 'true');
      expect(tab('Personalization').tabIndex).toBe(0);
      expect(tab('General').tabIndex).toBe(-1);
      await user.keyboard('{End}');
      expect(tab('Credit')).toHaveFocus();
      await user.keyboard('{ArrowRight}');
      expect(tab('General')).toHaveFocus();
      await user.keyboard('{ArrowLeft}');
      expect(tab('Credit')).toHaveFocus();
      await user.keyboard('{Home}');
      expect(tab('General')).toHaveFocus();
      expect(useUiStore.getState().settingsTab).toBe('general');
    });

    it('opens on the tab a deep link set', () => {
      useUiStore.getState().setShowSettings(true, 'api');
      renderSettings();
      expect(screen.getByRole('tab', { name: 'API & tools' })).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByRole('heading', { name: 'Your keys' })).toBeInTheDocument();
    });

    it('opens on General when no tab is named', () => {
      useUiStore.getState().setSettingsTab('credit');
      useUiStore.getState().setShowSettings(true);
      renderSettings();
      expect(screen.getByRole('tab', { name: 'General' })).toHaveAttribute('aria-selected', 'true');
    });

    it('reads a tab from the URL hash and ignores any other hash', () => {
      expect(settingsTabFromHash('#api')).toBe('api');
      expect(settingsTabFromHash('#personalization')).toBe('personalization');
      expect(settingsTabFromHash('#munin-code')).toBeNull();
      expect(settingsTabFromHash('')).toBeNull();
    });

    it('keeps a half-edited field when another tab is looked at', async () => {
      const user = userEvent.setup();
      renderSettings();
      await user.clear(screen.getByLabelText('Full name'));
      await user.type(screen.getByLabelText('Full name'), 'New Name');
      await openTab(user, 'Credit');
      await openTab(user, /General/);
      expect(screen.getByLabelText('Full name')).toHaveValue('New Name');
    });

    it('marks a tab with unsaved changes, and says so next to its Save', async () => {
      const user = userEvent.setup();
      renderSettings();
      expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
      await user.type(screen.getByLabelText('Full name'), 'x');
      expect(screen.getByText('Unsaved changes')).toBeVisible();
      expect(screen.getByRole('tab', { name: /^General\s*\(unsaved changes\)$/ })).toBeInTheDocument();
      await user.clear(screen.getByLabelText('Full name'));
      await user.type(screen.getByLabelText('Full name'), 'Test User');
      expect(screen.getByRole('tab', { name: 'General' })).toBeInTheDocument();
    });
  });

  describe('per-tab Save', () => {
    it('General saves the account fields only', async () => {
      const user = userEvent.setup();
      let accountBody: unknown = null;
      let profileSaves = 0;
      server.use(
        http.patch('*/auth/me', async ({ request }) => { accountBody = await request.json(); return HttpResponse.json({ ...PROFILE, ...(accountBody as object) }); }),
        http.put('/api/profile', () => { profileSaves += 1; return HttpResponse.json({}); }),
      );
      renderSettings();
      await user.type(screen.getByLabelText('What should Munin call you?'), '2');
      await user.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(accountBody).toEqual({ full_name: 'Test User', nickname: 'tester2', avatar: '' }));
      expect(profileSaves).toBe(0);
      await waitFor(() => expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument());
    });

    it("Personalization saves its own three fields and leaves the account alone", async () => {
      const user = userEvent.setup();
      let profileBody: unknown = null;
      let accountSaves = 0;
      server.use(
        http.get('/api/profile', () => HttpResponse.json({ user_email: 'test@test.com', about_me: 'stored', default_persona: 'chat' })),
        http.put('/api/profile', async ({ request }) => { profileBody = await request.json(); return HttpResponse.json({}); }),
        http.patch('*/auth/me', () => { accountSaves += 1; return HttpResponse.json(PROFILE); }),
      );
      renderSettings();
      await openTab(user, 'Personalization');
      await waitFor(() => expect(screen.getByLabelText('About you')).toBeEnabled());
      await user.type(screen.getByLabelText('How should Munin respond?'), 'Short.');
      expect(screen.getByText('Unsaved changes')).toBeVisible();
      await user.click(screen.getByRole('button', { name: 'Save' }));
      // PUT /api/profile writes only the keys sent; default_persona stays as stored.
      await waitFor(() => expect(profileBody).toEqual({ about_me: 'stored', response_format: 'Short.', timezone: null }));
      expect(accountSaves).toBe(0);
      await waitFor(() => expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument());
    });
  });

  describe('profile picture', () => {
    const fileInput = (container: HTMLElement) => container.querySelector('input[type="file"]') as HTMLInputElement;
    const picture = (container: HTMLElement) => container.querySelector('img');

    it('is a labelled group that states the size limit up front', () => {
      renderSettings();
      expect(screen.getByRole('group', { name: 'Profile picture' })).toBeInTheDocument();
      expect(screen.getByText('Image up to 150 KB')).toBeInTheDocument();
    });

    it('shows a too-large image as inline text, not an alert dialog', async () => {
      const user = userEvent.setup();
      const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
      const { container } = renderSettings();
      const big = new File([new Uint8Array(200_000)], 'big.png', { type: 'image/png' });
      await user.upload(fileInput(container), big);
      expect(screen.getByRole('alert')).toHaveTextContent('That image is 200 KB. Choose one up to 150 KB.');
      expect(alertSpy).not.toHaveBeenCalled();
      expect(picture(container)).toBeNull();
    });

    it('clears the file input so the same file can be picked again', async () => {
      const user = userEvent.setup();
      const { container } = renderSettings();
      const input = fileInput(container);
      const small = new File([new Uint8Array(10)], 'me.png', { type: 'image/png' });
      await user.upload(input, small);
      await waitFor(() => expect(picture(container)).not.toBeNull());
      expect(input.value).toBe('');
    });

    it('says a changed picture is not saved until Save', async () => {
      const user = userEvent.setup();
      server.use(http.patch('*/auth/me', async ({ request }) => HttpResponse.json({ ...PROFILE, ...(await request.json() as object) })));
      const { container } = renderSettings();
      const small = new File([new Uint8Array(10)], 'me.png', { type: 'image/png' });
      await user.upload(fileInput(container), small);
      expect(await screen.findByText('Unsaved changes')).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument());
    });
  });

  describe('API usage', () => {
    const withUsage = (current_month: object) => server.use(http.get('/api/usage/me', () => HttpResponse.json({ current_month, api_keys: [] })));

    it('is one line: tokens of the limit, API requests, no rate limit', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 230000, tokens_limit: 1000000, tokens_remaining: 770000, requests: 50, api_requests: 42, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      const line = (await screen.findByText('230K of 1M tokens this month')).closest('p') as HTMLElement;
      expect(line).toHaveTextContent('230K of 1M tokens this month · 42 requests · no rate limit');
      expect(screen.getByText(/browser chat is not counted/)).toBeInTheDocument();
    });

    it('counts weighted tokens and shows the input/output split', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 1200000, tokens_limit: 100000000, tokens_remaining: 98800000, tokens_input: 9800000,
        tokens_output: 220000, input_weight: 0.1, requests: 9, api_requests: 9, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      const line = (await screen.findByText('1.2M of 100M weighted tokens this month')).closest('p') as HTMLElement;
      expect(line).toHaveTextContent('1.2M of 100M weighted tokens this month · 9 requests');
      expect(screen.getByText('Input 9.8M (counted at 0.1) + output 220K')).toBeInTheDocument();
      expect(screen.getByText(
        'Output tokens count fully, input tokens count at a tenth, because repeated context is cached.')).toBeInTheDocument();
      expect(screen.getByRole('progressbar', { name: 'Monthly token usage' })).toHaveAttribute('aria-valuenow', '1');
    });

    it('hides the line until usage has loaded', async () => {
      const user = userEvent.setup();
      server.use(http.get('/api/usage/me', () => new Promise(() => { /* never resolves */ })));
      renderSettings();
      await openTab(user, 'API & tools');
      expect(screen.queryByText(/tokens this month/)).not.toBeInTheDocument();
      expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    });

    it('counts all requests when the server does not report API requests apart', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 0, tokens_limit: 1000000, tokens_remaining: 1000000, requests: 1, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      expect(await screen.findByText('· 1 request')).toBeInTheDocument();
    });

    it.each([
      [420000, 42, 'bg-accent'],
      [750000, 75, 'bg-warning'],
      [950000, 95, 'bg-error'],
    ])('fills the bar in a defined colour at %i tokens', async (used, percent, colour) => {
      const user = userEvent.setup();
      withUsage({ tokens_used: used, tokens_limit: 1000000, tokens_remaining: 1000000 - used, requests: 3, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      const bar = await screen.findByRole('progressbar', { name: 'Monthly token usage' });
      expect(bar).toHaveAttribute('aria-valuenow', String(percent));
      const fill = bar.firstElementChild as HTMLElement;
      expect(fill).toHaveClass(colour);
      expect(fill.style.width).toBe(`${percent}%`);
    });

    it('says so when an admin paused API access', async () => {
      const user = userEvent.setup();
      server.use(http.get('/api/usage/me', () => HttpResponse.json({
        current_month: { tokens_used: 0, tokens_limit: 1000000, tokens_remaining: 1000000, requests: 0, tools_used: {} },
        api_keys: [], disabled: true,
      })));
      renderSettings();
      await openTab(user, 'API & tools');
      expect(await screen.findByText(/API access paused by an admin/)).toBeInTheDocument();
    });

    it('has no paused note for an active user', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 1000, tokens_limit: 1000000, tokens_remaining: 999000, requests: 1, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      await screen.findByText(/tokens this month/);
      expect(screen.queryByText(/API access paused/)).not.toBeInTheDocument();
    });

    it('shows free tokens and a reset in the line and bar', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 300000, tokens_limit: 1500000, tokens_remaining: 1200000, tokens_granted: 500000,
        reset_at: '2026-12-10T09:00:00+00:00', requests: 2, api_requests: 2, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      const line = (await screen.findByText(/300K of 1\.5M tokens since/)).closest('p') as HTMLElement;
      expect(line).toHaveTextContent('includes 500K free tokens');
      expect(screen.getByRole('progressbar', { name: 'Monthly token usage' })).toHaveAttribute('aria-valuenow', '20');
    });

    it('has no bar when the limit is lifted', async () => {
      const user = userEvent.setup();
      withUsage({ tokens_used: 3000000, tokens_limit: null, tokens_remaining: null, unlimited: true, requests: 2, tools_used: {} });
      renderSettings();
      await openTab(user, 'API & tools');
      const line = (await screen.findByText('3M tokens this month')).closest('p') as HTMLElement;
      expect(line).toHaveTextContent('no monthly limit');
      expect(screen.queryByRole('progressbar', { name: 'Monthly token usage' })).not.toBeInTheDocument();
    });

    it('says why a new key is refused while paused', async () => {
      const user = userEvent.setup();
      server.use(http.post('/api/keys', () => HttpResponse.json(
        { error: { code: 'api_disabled', message: 'API access paused by an admin.' } }, { status: 403 })));
      renderSettings();
      await openTab(user, 'API & tools');
      const create = await screen.findAllByRole('button', { name: /create|generate/i });
      await user.click(create[0]);
      expect(await screen.findByText('API access paused by an admin.')).toBeInTheDocument();
    });
  });

  describe('key list', () => {
    const KEYS = [
      { id: 'k1', name: 'Munin Code (laptop)', key_prefix: 'sk-munin-ab12', created_at: '2026-11-01T10:00:00Z', last_used_at: '2026-12-19T10:00:00Z', revoked: false },
      { id: 'k2', name: 'research script', key_prefix: 'sk-munin-cd34', created_at: '2026-10-01T10:00:00Z', last_used_at: null, revoked: false },
      { id: 'k3', name: 'old', key_prefix: 'sk-munin-ef56', created_at: '2026-09-01T10:00:00Z', last_used_at: null, revoked: true },
    ];

    it('badges the keys Munin Code made, and only those', async () => {
      const user = userEvent.setup();
      server.use(http.get('/api/keys', () => HttpResponse.json({ keys: KEYS })));
      renderSettings();
      await openTab(user, 'API & tools');
      const row = (name: string) => (screen.getByText(name).closest('li') as HTMLElement);
      await screen.findByText('Munin Code (laptop)');
      expect(within(row('Munin Code (laptop)')).getByText('Munin Code')).toBeInTheDocument();
      expect(within(row('research script')).queryByText('Munin Code')).not.toBeInTheDocument();
    });

    it('shows revoked keys struck through, not faded', async () => {
      const user = userEvent.setup();
      server.use(http.get('/api/keys', () => HttpResponse.json({ keys: KEYS })));
      renderSettings();
      await openTab(user, 'API & tools');
      await user.click(await screen.findByText('1 revoked key'));
      const name = screen.getByText('old');
      expect(name).toHaveClass('line-through', 'text-text-secondary');
      expect(name.closest('.opacity-60')).toBeNull();
    });
  });

  it('no longer holds the admin announcement, which lives in the Admin Dashboard', () => {
    useUserStore.setState({ isAdmin: true });
    renderSettings();
    expect(screen.queryByLabelText('Announcement message')).not.toBeInTheDocument();
  });

  describe('Munin profile load', () => {
    const saveButton = () => screen.getByRole('button', { name: 'Save' });
    const aboutYou = () => screen.getByLabelText('About you');

    it('keeps Personalization Save off when the profile failed to load, while General still saves', async () => {
      const user = userEvent.setup();
      let profileSaves = 0, accountSaves = 0;
      server.use(
        http.get('/api/profile', () => new HttpResponse(null, { status: 500 })),
        http.put('/api/profile', () => { profileSaves += 1; return HttpResponse.json({}); }),
        http.patch('*/auth/me', async ({ request }) => { accountSaves += 1; return HttpResponse.json({ ...PROFILE, ...(await request.json() as object) }); }),
      );
      renderSettings();
      await openTab(user, 'Personalization');
      expect(await screen.findByText(/Could not load your Munin profile/)).toBeInTheDocument();
      expect(aboutYou()).toBeDisabled();
      expect(saveButton()).toBeDisabled();
      await openTab(user, 'General');
      await user.click(saveButton());
      await waitFor(() => expect(accountSaves).toBe(1));
      expect(profileSaves).toBe(0);
    });

    it('keeps the profile fields off while the profile is still loading', async () => {
      const user = userEvent.setup();
      let finish!: () => void;
      const held = new Promise<void>(resolve => { finish = resolve; });
      server.use(http.get('/api/profile', async () => {
        await held;
        return HttpResponse.json({ user_email: 'test@test.com', about_me: 'stored' });
      }));
      renderSettings();
      await openTab(user, 'Personalization');
      expect(aboutYou()).toBeDisabled();
      finish();
      await waitFor(() => expect(aboutYou()).toBeEnabled());
      expect(screen.getByDisplayValue('stored')).toBeInTheDocument();
    });

    it('saves the profile when none exists yet', async () => {
      const user = userEvent.setup();
      let profileSaves = 0;
      server.use(
        http.get('/api/profile', () => new HttpResponse(null, { status: 404 })),
        http.put('/api/profile', () => { profileSaves += 1; return HttpResponse.json({ user_email: 'test@test.com' }); }),
      );
      renderSettings();
      await openTab(user, 'Personalization');
      await waitFor(() => expect(aboutYou()).toBeEnabled());
      expect(screen.queryByText(/Could not load your Munin profile/)).not.toBeInTheDocument();
      await user.click(saveButton());
      await waitFor(() => expect(profileSaves).toBe(1));
    });

    it('Retry loads the stored values and turns saving back on', async () => {
      const user = userEvent.setup();
      let fail = true;
      server.use(http.get('/api/profile', () => (fail
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json({ user_email: 'test@test.com', about_me: 'stored' }))));
      renderSettings();
      await openTab(user, 'Personalization');
      const notice = (await screen.findByText(/Could not load your Munin profile/)).closest('[role="alert"]') as HTMLElement;
      fail = false;
      await user.click(within(notice).getByRole('button', { name: 'Retry' }));
      await waitFor(() => expect(aboutYou()).toBeEnabled());
      expect(saveButton()).toBeEnabled();
      expect(screen.getByDisplayValue('stored')).toBeInTheDocument();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });
  });

  describe('failures that used to be silent', () => {
    it('says the save failed', async () => {
      const user = userEvent.setup();
      server.use(http.patch('*/auth/me', () => new HttpResponse(null, { status: 500 })));
      renderSettings();
      await user.click(screen.getByRole('button', { name: 'Save' }));
      expect(await screen.findByText(/Could not save your changes/)).toBeInTheDocument();
    });

    it('says the reset failed', async () => {
      const user = userEvent.setup();
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      server.use(http.delete('/api/profile', () => new HttpResponse(null, { status: 500 })));
      renderSettings();
      await openTab(user, 'Personalization');
      await user.click(await screen.findByRole('button', { name: 'Reset' }));
      expect(await screen.findByText(/Could not reset your profile/)).toBeInTheDocument();
    });

    it('says revoking a key failed', async () => {
      const user = userEvent.setup();
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      server.use(http.delete('/api/keys/:id', () => new HttpResponse(null, { status: 500 })));
      renderSettings();
      await openTab(user, 'API & tools');
      await screen.findByText('laptop');
      await user.click(screen.getByRole('button', { name: 'Revoke laptop' }));
      expect(await screen.findByText(/Could not revoke the key/)).toBeInTheDocument();
    });

    it('does not claim there are no keys when the list failed to load, and Retry recovers', async () => {
      const user = userEvent.setup();
      let fail = true;
      server.use(http.get('/api/keys', () => (fail
        ? new HttpResponse(null, { status: 500 })
        : HttpResponse.json({ keys: [] }))));
      renderSettings();
      await openTab(user, 'API & tools');
      const message = await screen.findByText('Could not load your API keys.');
      expect(screen.queryByText(/No API keys yet/)).not.toBeInTheDocument();
      fail = false;
      await user.click(within(message.closest('[role="alert"]') as HTMLElement).getByRole('button', { name: 'Retry' }));
      expect(await screen.findByText(/No API keys yet/)).toBeInTheDocument();
      expect(screen.queryByText('Could not load your API keys.')).not.toBeInTheDocument();
    });
  });

  describe('accessible names', () => {
    it('ties each label to its control and names the icon-only and repeated buttons', async () => {
      const user = userEvent.setup();
      useUserStore.setState({ personas: [{ id: 'chat', name: 'Chat' }] } as never);
      renderSettings();
      expect(screen.getByLabelText('Full name')).toHaveValue('Test User');
      expect(screen.getByLabelText('What should Munin call you?')).toHaveValue('tester');
      expect(screen.getByRole('button', { name: 'Change profile picture' })).toBeInTheDocument();
      await openTab(user, 'Personalization');
      expect(screen.getByLabelText('About you').tagName).toBe('TEXTAREA');
      expect(screen.getByLabelText('How should Munin respond?').tagName).toBe('TEXTAREA');
      expect(screen.getByLabelText('Timezone').tagName).toBe('SELECT');
      await openTab(user, 'API & tools');
      expect(await screen.findByRole('button', { name: 'Revoke laptop' })).toBeInTheDocument();
    });
  });

  describe('timezone', () => {
    const select = () => screen.getByLabelText('Timezone') as HTMLSelectElement;
    const withStored = (timezone: string) => server.use(http.get('/api/profile', () => HttpResponse.json({ user_email: 'test@test.com', timezone })));

    it('offers zones the short list missed, with no duplicate options', () => {
      renderSettings();
      const values = Array.from(select().options).map(o => o.value);
      expect(values).toEqual(expect.arrayContaining(['UTC', 'Africa/Nairobi', 'America/Sao_Paulo', 'Asia/Dubai']));
      expect(new Set(values).size).toBe(values.length);
    });

    it("offers this device's zone first", () => {
      renderSettings();
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const first = select().options[1];
      expect(first.value).toBe(zone);
      expect(first.textContent).toBe(`${zone} (this device)`);
    });

    it('shows a stored zone that is not in the list', async () => {
      withStored('US/Eastern');
      renderSettings();
      await waitFor(() => expect(select()).toHaveValue('US/Eastern'));
    });

    it('shows a stored zone that is in the list', async () => {
      withStored('Africa/Nairobi');
      renderSettings();
      await waitFor(() => expect(select()).toHaveValue('Africa/Nairobi'));
    });
  });
});
