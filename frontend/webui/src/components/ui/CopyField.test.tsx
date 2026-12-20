import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { CopyField } from './CopyField';

describe('CopyField', () => {
  it('shows the label and value as a named group and copies the value', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<CopyField label="Base URL" value="https://api.example.org/v1" />);
    const group = screen.getByRole('group', { name: 'Base URL' });
    expect(group).toHaveTextContent('https://api.example.org/v1');
    await user.click(screen.getByRole('button', { name: 'Copy Base URL' }));
    expect(write).toHaveBeenCalledWith('https://api.example.org/v1');
  });

  it('wraps long values at any point only where needed, not break-all', () => {
    render(<CopyField label="Exact model" value="qwen4-35b-a3b-nvfp4-abl" />);
    const code = screen.getByText('qwen4-35b-a3b-nvfp4-abl');
    expect(code.className).toContain('wrap-anywhere');
    expect(code.className).not.toContain('break-all');
  });

  it('takes a custom copy label and a hint', () => {
    render(<CopyField label="Model" value="munin" copyLabel="Copy model alias" hint="The model serving now." />);
    expect(screen.getByRole('button', { name: 'Copy model alias' })).toBeInTheDocument();
    expect(screen.getByText('The model serving now.')).toBeInTheDocument();
  });
});
