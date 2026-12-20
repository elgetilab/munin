import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MuninCodeDialog } from './MuninCodeDialog';
import { useUiStore, _resetUiStoreForTests } from '../stores/uiStore';

describe('MuninCodeDialog', () => {
  beforeEach(() => _resetUiStoreForTests());

  it('links to Your keys in Settings > API & tools', async () => {
    const user = userEvent.setup();
    useUiStore.setState({ showMuninCode: true, showAdmin: true });
    render(<MuninCodeDialog />);
    const link = screen.getByRole('link', { name: 'Your keys' });
    expect(link).toHaveAttribute('href', '/#api');
    await user.click(link);
    const ui = useUiStore.getState();
    expect(ui.showMuninCode).toBe(false);
    expect(ui.showAdmin).toBe(false);
    expect(ui.showSettings).toBe(true);
    expect(ui.settingsTab).toBe('api');
  });
});
