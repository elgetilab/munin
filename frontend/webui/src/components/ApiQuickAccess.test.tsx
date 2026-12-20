import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { API_PUBLIC_URL } from '../lib/urls';
import { ApiQuickAccess } from './ApiQuickAccess';

const example = () => screen.getByTestId('api-example');

function captureKeyPosts(key = 'sk-munin-quick') {
  const names: string[] = [];
  server.use(http.post('/api/keys', async ({ request }) => {
    const name = ((await request.json()) as { name: string }).name;
    names.push(name);
    return HttpResponse.json({ id: `key_${names.length}`, key: `${key}${names.length > 1 ? names.length : ''}`, key_prefix: key, name, created_at: '' });
  }));
  return names;
}

describe('ApiQuickAccess', () => {
  it('is a section named by its visible heading', () => {
    render(<ApiQuickAccess />);
    expect(screen.getByRole('region', { name: 'Connect a client' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Connect a client' })).toBeInTheDocument();
  });

  it('shows the base URL, the alias and the exact served model from /api/system', async () => {
    render(<ApiQuickAccess />);
    expect(within(screen.getByRole('group', { name: 'Base URL' })).getByText(API_PUBLIC_URL)).toBeInTheDocument();
    expect(within(screen.getByRole('group', { name: 'Model' })).getByText('munin', { selector: 'code.select-all' })).toBeInTheDocument();
    expect(await screen.findByText('qwen4-35b-a3b-nvfp4-abl')).toBeInTheDocument();
    expect(screen.getByText(/today Qwen4-35B-A3B with a 262,144-token context window/)).toBeInTheDocument();
  });

  it('still works with the alias alone when the facts do not load', async () => {
    server.use(http.get('/api/system', () => new HttpResponse(null, { status: 503 })));
    render(<ApiQuickAccess />);
    expect(screen.getByText('munin', { selector: 'code.select-all' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('Exact model')).not.toBeInTheDocument());
  });

  it('copies the base URL and announces it', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<ApiQuickAccess />);
    const field = screen.getByRole('group', { name: 'Base URL' });
    await user.click(within(field).getByRole('button', { name: 'Copy Base URL' }));
    expect(write).toHaveBeenCalledWith(API_PUBLIC_URL);
    expect(within(field).getByRole('button', { name: 'Copy Base URL' })).toHaveTextContent('Copied');
    expect(within(field).getByRole('status')).toHaveTextContent('Copied');
  });

  it('says Copied only after the clipboard resolves', async () => {
    const user = userEvent.setup();
    let resolve: () => void = () => {};
    vi.spyOn(navigator.clipboard, 'writeText').mockImplementation(() => new Promise<void>(r => { resolve = r; }));
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Copy environment variables' }));
    expect(screen.queryByText('Copied')).not.toBeInTheDocument();
    await act(async () => { resolve(); });
    expect(screen.getByRole('button', { name: 'Copy environment variables' })).toHaveTextContent('Copied');
  });

  it('shows a copy failure with a hint to copy by hand', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Copy environment variables' }));
    expect(screen.getByRole('button', { name: 'Copy environment variables' })).toHaveTextContent('Copy failed');
    expect(screen.getByText('Select the text above and copy it by hand.')).toBeInTheDocument();
  });

  it('creates a key with an automatic name when none is given, shows it once and tells the parent', async () => {
    const user = userEvent.setup();
    const names = captureKeyPosts();
    const onKeyCreated = vi.fn();
    render(<ApiQuickAccess onKeyCreated={onKeyCreated} />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    const field = await screen.findByRole('group', { name: 'API key' });
    expect(field).toHaveTextContent('sk-munin-quick');
    expect(names).toHaveLength(1);
    expect(names[0]).toMatch(/^Quick key \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
    expect(onKeyCreated).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Save it now, it is not shown again\..*listed under Your keys/)).toBeInTheDocument();
  });

  it('sends the optional name and clears the field after creating', async () => {
    const user = userEvent.setup();
    const names = captureKeyPosts();
    render(<ApiQuickAccess />);
    const input = screen.getByLabelText('Key name (optional)');
    await user.type(input, '  my laptop  ');
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    await screen.findByRole('group', { name: 'API key' });
    expect(names).toEqual(['my laptop']);
    expect(input).toHaveValue('');
    expect(screen.getByText(/"my laptop" is listed under Your keys/)).toBeInTheDocument();
  });

  it('creates with Enter in the name field', async () => {
    const user = userEvent.setup();
    const names = captureKeyPosts();
    render(<ApiQuickAccess />);
    await user.type(screen.getByLabelText('Key name (optional)'), 'script{Enter}');
    await screen.findByRole('group', { name: 'API key' });
    expect(names).toEqual(['script']);
  });

  it('generates another key without a reload, showing the newest', async () => {
    const user = userEvent.setup();
    const names = captureKeyPosts();
    const onKeyCreated = vi.fn();
    render(<ApiQuickAccess onKeyCreated={onKeyCreated} />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    await screen.findByText('sk-munin-quick');
    await user.click(screen.getByRole('button', { name: 'Generate another key' }));
    expect(await screen.findByText('sk-munin-quick2')).toBeInTheDocument();
    expect(screen.queryByText('sk-munin-quick')).not.toBeInTheDocument();
    expect(names).toHaveLength(2);
    expect(onKeyCreated).toHaveBeenCalledTimes(2);
  });

  it('shows an error when the key cannot be created', async () => {
    const user = userEvent.setup();
    const onKeyCreated = vi.fn();
    server.use(http.post('/api/keys', () => new HttpResponse(null, { status: 500 })));
    render(<ApiQuickAccess onKeyCreated={onKeyCreated} />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    expect(await screen.findByText('Could not create a key. Please try again.')).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'API key' })).not.toBeInTheDocument();
    expect(onKeyCreated).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Generate a key' })).toBeEnabled();
  });

  it('shows the placeholder key in every example before a key exists', async () => {
    const user = userEvent.setup();
    render(<ApiQuickAccess />);
    expect(example()).toHaveTextContent('OPENAI_API_KEY=sk-munin-...');
    await user.click(screen.getByRole('tab', { name: 'Python' }));
    expect(example()).toHaveTextContent('api_key="sk-munin-..."');
    await user.click(screen.getByRole('tab', { name: 'curl' }));
    expect(example()).toHaveTextContent('Authorization: Bearer sk-munin-...');
  });

  it('fills the new key into all three examples and copies each', async () => {
    const user = userEvent.setup();
    captureKeyPosts();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    await screen.findByRole('group', { name: 'API key' });

    await user.click(screen.getByRole('button', { name: 'Copy environment variables' }));
    expect(write).toHaveBeenLastCalledWith(`OPENAI_BASE_URL=${API_PUBLIC_URL}\nOPENAI_API_KEY=sk-munin-quick\nOPENAI_MODEL=munin`);

    await user.click(screen.getByRole('tab', { name: 'Python' }));
    expect(example()).toHaveTextContent('from openai import OpenAI');
    await user.click(screen.getByRole('button', { name: 'Copy Python example' }));
    const py = write.mock.lastCall?.[0] ?? '';
    expect(py).toContain('api_key="sk-munin-quick"');
    expect(py).toContain(`base_url="${API_PUBLIC_URL}"`);
    expect(py).toContain('model="munin"');

    await user.click(screen.getByRole('tab', { name: 'curl' }));
    await user.click(screen.getByRole('button', { name: 'Copy curl example' }));
    const curl = write.mock.lastCall?.[0] ?? '';
    expect(curl).toContain(`curl ${API_PUBLIC_URL}/chat/completions`);
    expect(curl).toContain('Authorization: Bearer sk-munin-quick');
    expect(curl).toContain('"model": "munin"');
  });

  it('moves between example tabs with the arrow keys, Home and End', async () => {
    const user = userEvent.setup();
    render(<ApiQuickAccess />);
    const env = screen.getByRole('tab', { name: 'Environment' });
    const py = screen.getByRole('tab', { name: 'Python' });
    const curl = screen.getByRole('tab', { name: 'curl' });
    expect(env).toHaveAttribute('tabindex', '0');
    expect(py).toHaveAttribute('tabindex', '-1');
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', env.id);

    env.focus();
    await user.keyboard('{ArrowRight}');
    expect(py).toHaveFocus();
    expect(py).toHaveAttribute('aria-selected', 'true');
    expect(py).toHaveAttribute('tabindex', '0');
    expect(env).toHaveAttribute('tabindex', '-1');
    expect(example()).toHaveTextContent('from openai import OpenAI');

    await user.keyboard('{End}');
    expect(curl).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    expect(env).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(curl).toHaveFocus();
    await user.keyboard('{Home}');
    expect(env).toHaveFocus();
    expect(env).toHaveAttribute('aria-selected', 'true');
  });
});
