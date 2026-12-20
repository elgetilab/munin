import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { MuninCodeSetup } from './MuninCodeSetup';

const LINUX = 'curl -fsSL https://muninai.org/munin-code/install.sh | sh -s -- ABCD-EFGH';
const WINDOWS = 'powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((irm https://muninai.org/munin-code/install.ps1))) -Code ABCD-EFGH"';

const command = () => screen.getByTestId('munin-code-command');

async function getCommand(user: ReturnType<typeof userEvent.setup>) {
  render(<MuninCodeSetup />);
  await user.click(screen.getByRole('button', { name: 'Get install command' }));
  await screen.findByTestId('munin-code-command');
}

describe('MuninCodeSetup', () => {
  it('says what it is and shows no command before asking for one', () => {
    render(<MuninCodeSetup />);
    expect(screen.getByRole('heading', { name: 'Munin Code' })).toBeInTheDocument();
    expect(screen.getByText(/terminal coding assistant on your computer, powered by Qwen Code/)).toBeInTheDocument();
    expect(screen.getByText(/listed under Your keys as "Munin Code \(computer name\)"/)).toBeInTheDocument();
    expect(screen.queryByTestId('munin-code-command')).not.toBeInTheDocument();
  });

  it('calls the connect endpoint once per click', async () => {
    const user = userEvent.setup();
    let calls = 0;
    server.use(http.post('/api/munin-code/connect', () => {
      calls += 1;
      return HttpResponse.json({ code: 'ABCD-EFGH', expires_at: new Date().toISOString(), linux: LINUX, windows: WINDOWS });
    }));
    await getCommand(user);
    expect(calls).toBe(1);
    expect(screen.getByText(/Valid for 15 minutes.*works once/)).toBeInTheDocument();
  });

  it('shows the command for the selected tab', async () => {
    const user = userEvent.setup();
    await getCommand(user);
    await user.click(screen.getByRole('tab', { name: 'Linux' }));
    expect(screen.getByRole('tab', { name: 'Linux' })).toHaveAttribute('aria-selected', 'true');
    expect(command()).toHaveTextContent(LINUX);
    expect(screen.getByText(/Open a terminal, paste the command and press Enter/)).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Windows' }));
    expect(command()).toHaveTextContent(WINDOWS);
    expect(screen.getByText(/Open PowerShell, paste the command and press Enter/)).toBeInTheDocument();
    expect(screen.getByText('munin-code')).toBeInTheDocument();
  });

  it('copies the command of the selected tab', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    await getCommand(user);
    await user.click(screen.getByRole('tab', { name: 'Linux' }));
    await user.click(screen.getByRole('button', { name: 'Copy install command' }));
    expect(write).toHaveBeenCalledWith(LINUX);
    expect(screen.getByRole('button', { name: 'Copy install command' })).toHaveTextContent('Copied');
    expect(screen.getByRole('status')).toHaveTextContent('Copied');
  });

  it('says the copy failed when the browser refuses it', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    await getCommand(user);
    await user.click(screen.getByRole('button', { name: 'Copy install command' }));
    expect(await screen.findByText(/Select the command above and copy it by hand/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy install command' })).toHaveTextContent('Copy failed');
  });

  it('moves between the platform tabs with the arrow keys (roving tabindex)', async () => {
    const user = userEvent.setup();
    await getCommand(user);
    const windows = screen.getByRole('tab', { name: 'Windows' });
    const linux = screen.getByRole('tab', { name: 'Linux' });
    await user.click(windows);
    expect(windows).toHaveAttribute('tabindex', '0');
    expect(linux).toHaveAttribute('tabindex', '-1');

    await user.keyboard('{ArrowRight}');
    expect(linux).toHaveFocus();
    expect(linux).toHaveAttribute('aria-selected', 'true');
    expect(linux).toHaveAttribute('tabindex', '0');
    expect(windows).toHaveAttribute('tabindex', '-1');
    expect(command()).toHaveTextContent(LINUX);
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', linux.id);

    await user.keyboard('{ArrowRight}');
    expect(windows).toHaveFocus();
    expect(command()).toHaveTextContent(WINDOWS);
    await user.keyboard('{ArrowLeft}');
    expect(linux).toHaveFocus();
    await user.keyboard('{Home}');
    expect(windows).toHaveFocus();
    await user.keyboard('{End}');
    expect(linux).toHaveFocus();
  });

  it('in the dialog variant brings no heading and points to Settings', () => {
    render(<MuninCodeSetup variant="dialog" />);
    expect(screen.queryByRole('heading', { name: 'Munin Code' })).not.toBeInTheDocument();
    expect(screen.getByText(/listed in Settings under API & tools, Your keys/)).toBeInTheDocument();
  });

  it('shows an error when the server refuses, and a retry can succeed', async () => {
    const user = userEvent.setup();
    let fail = true;
    server.use(http.post('/api/munin-code/connect', () => (fail
      ? new HttpResponse(null, { status: 500 })
      : HttpResponse.json({ code: 'ABCD-EFGH', expires_at: new Date().toISOString(), linux: LINUX, windows: WINDOWS }))));
    render(<MuninCodeSetup />);
    await user.click(screen.getByRole('button', { name: 'Get install command' }));
    expect(await screen.findByText(/Could not create an install command/)).toBeInTheDocument();
    expect(screen.queryByTestId('munin-code-command')).not.toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole('button', { name: 'Get install command' }));
    await waitFor(() => expect(screen.queryByText(/Could not create an install command/)).not.toBeInTheDocument());
    expect(command()).toBeInTheDocument();
  });
});
