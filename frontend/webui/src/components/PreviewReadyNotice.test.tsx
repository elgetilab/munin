import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { NOTICE_MS, PreviewReadyNotice } from './PreviewReadyNotice';
import { useUiStore, _resetUiStoreForTests } from '../stores/uiStore';

describe('PreviewReadyNotice', () => {
  beforeEach(() => _resetUiStoreForTests());
  afterEach(() => vi.useRealTimers());

  it('names what is ready and opens it in the panel', async () => {
    useUiStore.setState({ previewNotice: { id: 'h1', title: 'Pong' } });
    render(<PreviewReadyNotice />);
    expect(screen.getByRole('status')).toHaveTextContent('Preview ready: Pong');
    await userEvent.click(screen.getByRole('button', { name: 'Open' }));
    const ui = useUiStore.getState();
    expect(ui.artifactPanelOpen).toBe(true);
    expect(ui.selectedArtifactId).toBe('h1');
    expect(ui.previewNotice).toBeNull();
  });

  it('goes away by itself', () => {
    vi.useFakeTimers();
    useUiStore.setState({ previewNotice: { id: 'h1', title: 'Pong' } });
    render(<PreviewReadyNotice />);
    act(() => { vi.advanceTimersByTime(NOTICE_MS); });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('goes away when the user scrolls, not when the transcript does', () => {
    useUiStore.setState({ previewNotice: { id: 'h1', title: 'Pong' } });
    render(<PreviewReadyNotice />);
    fireEvent.scroll(window);
    expect(screen.getByRole('status')).toBeInTheDocument();
    fireEvent.touchMove(document.body);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('can be dismissed', async () => {
    useUiStore.setState({ previewNotice: { id: 'h1', title: 'Pong' } });
    render(<PreviewReadyNotice />);
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(useUiStore.getState().previewNotice).toBeNull();
  });
});
