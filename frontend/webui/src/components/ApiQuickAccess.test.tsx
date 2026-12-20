import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { API_PUBLIC_URL } from '../lib/urls';
import { ApiQuickAccess } from './ApiQuickAccess';

describe('ApiQuickAccess', () => {
  it('shows the base URL, the alias and the exact served model from /api/system', async () => {
    render(<ApiQuickAccess />);
    expect(screen.getByText(API_PUBLIC_URL)).toBeInTheDocument();
    expect(screen.getByText('munin', { selector: 'code.select-all' })).toBeInTheDocument();
    expect(await screen.findByText('qwen4-35b-a3b-nvfp4-abl')).toBeInTheDocument();
    expect(screen.getByText(/today Qwen4-35B-A3B with a 262,144-token context window/)).toBeInTheDocument();
  });

  it('still works with the alias alone when the facts do not load', async () => {
    server.use(http.get('/api/system', () => new HttpResponse(null, { status: 503 })));
    render(<ApiQuickAccess />);
    expect(screen.getByText('munin', { selector: 'code.select-all' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('Exact model')).not.toBeInTheDocument());
  });

  it('copies the base URL', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Copy base url' }));
    expect(write).toHaveBeenCalledWith(API_PUBLIC_URL);
    expect(await screen.findByText('Copied!')).toBeInTheDocument();
  });

  it('creates a named key in one click, shows it once and tells the parent', async () => {
    const user = userEvent.setup();
    let name = '';
    server.use(http.post('/api/keys', async ({ request }) => {
      name = ((await request.json()) as { name: string }).name;
      return HttpResponse.json({ id: 'key_1', key: 'sk-munin-quick', key_prefix: 'sk-munin-quick', name, created_at: '' });
    }));
    const onKeyCreated = vi.fn();
    render(<ApiQuickAccess onKeyCreated={onKeyCreated} />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    expect(await screen.findByText('sk-munin-quick')).toBeInTheDocument();
    expect(name).toMatch(/^Quick key \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
    expect(onKeyCreated).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Generate a key' })).not.toBeInTheDocument();
  });

  it('copies all three values as environment variables, with the new key', async () => {
    const user = userEvent.setup();
    server.use(http.post('/api/keys', () => HttpResponse.json({ id: 'k', key: 'sk-munin-quick', key_prefix: 'sk-munin-quick', name: 'q', created_at: '' })));
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    await screen.findByText('sk-munin-quick');
    await user.click(screen.getByRole('button', { name: 'Copy as environment variables' }));
    expect(write).toHaveBeenCalledWith(`OPENAI_BASE_URL=${API_PUBLIC_URL}\nOPENAI_API_KEY=sk-munin-quick\nOPENAI_MODEL=munin`);
  });

  it('shows an error when the key cannot be created', async () => {
    const user = userEvent.setup();
    server.use(http.post('/api/keys', () => new HttpResponse(null, { status: 500 })));
    render(<ApiQuickAccess />);
    await user.click(screen.getByRole('button', { name: 'Generate a key' }));
    expect(await screen.findByText('Could not create a key. Please try again.')).toBeInTheDocument();
  });
});
