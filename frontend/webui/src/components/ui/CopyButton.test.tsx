import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { CopyButton } from './CopyButton';

describe('CopyButton', () => {
  it('copies the text and says Copied, also to screen readers', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    const onResult = vi.fn();
    render(<CopyButton text="hello" label="Copy greeting" onResult={onResult} />);
    const button = screen.getByRole('button', { name: 'Copy greeting' });
    expect(button).toHaveTextContent('Copy');
    expect(screen.getByRole('status')).toHaveTextContent('');
    await user.click(button);
    expect(write).toHaveBeenCalledWith('hello');
    expect(button).toHaveTextContent('Copied');
    expect(screen.getByRole('status')).toHaveTextContent('Copied');
    expect(onResult).toHaveBeenCalledWith('copied');
  });

  it('says Copied only after the clipboard resolves', async () => {
    const user = userEvent.setup();
    let resolve: () => void = () => {};
    vi.spyOn(navigator.clipboard, 'writeText').mockImplementation(() => new Promise<void>(r => { resolve = r; }));
    render(<CopyButton text="hello" label="Copy greeting" />);
    await user.click(screen.getByRole('button', { name: 'Copy greeting' }));
    expect(screen.getByRole('button', { name: 'Copy greeting' })).toHaveTextContent(/^Copy$/);
    await act(async () => { resolve(); });
    expect(screen.getByRole('button', { name: 'Copy greeting' })).toHaveTextContent('Copied');
  });

  it('says Copy failed when the browser refuses', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    const onResult = vi.fn();
    render(<CopyButton text="hello" label="Copy greeting" onResult={onResult} />);
    await user.click(screen.getByRole('button', { name: 'Copy greeting' }));
    expect(screen.getByRole('button', { name: 'Copy greeting' })).toHaveTextContent('Copy failed');
    expect(screen.getByRole('status')).toHaveTextContent('Copy failed');
    expect(onResult).toHaveBeenCalledWith('failed');
  });

  it('goes back to Copy after two seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
      render(<CopyButton text="hello" label="Copy greeting" />);
      await user.click(screen.getByRole('button', { name: 'Copy greeting' }));
      expect(screen.getByRole('button', { name: 'Copy greeting' })).toHaveTextContent('Copied');
      act(() => { vi.advanceTimersByTime(2100); });
      expect(screen.getByRole('button', { name: 'Copy greeting' })).toHaveTextContent(/^Copy$/);
    } finally {
      vi.useRealTimers();
    }
  });

  it('resets when the text changes', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    function Harness() {
      const [text, setText] = useState('one');
      return <><CopyButton text={text} label="Copy value" /><button onClick={() => setText('two')}>Change</button></>;
    }
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Copy value' }));
    expect(screen.getByRole('button', { name: 'Copy value' })).toHaveTextContent('Copied');
    await user.click(screen.getByRole('button', { name: 'Change' }));
    expect(screen.getByRole('button', { name: 'Copy value' })).toHaveTextContent(/^Copy$/);
  });
});
