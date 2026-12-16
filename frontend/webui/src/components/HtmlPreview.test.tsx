import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HtmlPreview } from './HtmlPreview';

const frame = () => screen.getByTestId('html-preview-frame') as HTMLIFrameElement;

function fromFrame(data: unknown, source: MessageEventSource | null = frame().contentWindow) {
  act(() => { window.dispatchEvent(new MessageEvent('message', { data, source })); });
}

describe('HtmlPreview', () => {
  afterEach(() => vi.restoreAllMocks());

  it('runs the page in a scripts-only sandbox with the policy in front', () => {
    render(<HtmlPreview html="<p>Pong</p>" title="Pong" />);
    const f = frame();
    expect(f.getAttribute('sandbox')).toBe('allow-scripts');
    expect(f.title).toBe('Pong');
    const doc = f.getAttribute('srcdoc')!;
    expect(doc.indexOf('Content-Security-Policy')).toBeLessThan(doc.indexOf('<p>Pong</p>'));
  });

  it('says what the page could not load, and its script errors', () => {
    render(<HtmlPreview html="<p>x</p>" title="x" />);
    fromFrame({ type: 'blocked', url: 'https://cdn.example.org/d3.js?k=1', directive: 'script-src-elem' });
    fromFrame({ type: 'error', message: 'd3 is not defined' });
    expect(screen.getByText('Blocked cdn.example.org/d3.js: previews have no network')).toBeInTheDocument();
    expect(screen.getByText('1 script error: d3 is not defined')).toBeInTheDocument();
  });

  it('ignores messages from any other window', () => {
    render(<HtmlPreview html="<p>x</p>" title="x" />);
    fromFrame({ type: 'error', message: 'spoofed' }, window);
    expect(screen.queryByText(/spoofed/)).not.toBeInTheDocument();
  });

  it('asks before opening a link, and opens it without an opener', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    render(<HtmlPreview html="<a href='https://example.org'>x</a>" title="x" />);
    fromFrame({ type: 'link', href: 'https://example.org/page' });
    expect(screen.getByTestId('preview-link')).toHaveTextContent('https://example.org/page');
    expect(open).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Open in new tab' }));
    expect(open).toHaveBeenCalledWith('https://example.org/page', '_blank', 'noopener,noreferrer');
    expect(screen.queryByTestId('preview-link')).not.toBeInTheDocument();
  });

  it('refuses a link that is not a web address', () => {
    render(<HtmlPreview html="<p>x</p>" title="x" />);
    fromFrame({ type: 'link', href: 'javascript:alert(1)' });
    expect(screen.getByText('This link cannot be opened from a preview.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open in new tab' })).not.toBeInTheDocument();
  });

  it('inlines a bundled library before running the page', async () => {
    render(<HtmlPreview html={'<script src="https://cdn.jsdelivr.net/npm/chart.js@3.9.1"></script><canvas></canvas>'} title="chart" />);
    await waitFor(() => expect(frame().getAttribute('srcdoc')).toContain('data-munin-library="chart.js"'), { timeout: 10000 });
    expect(frame().getAttribute('srcdoc')).not.toContain('cdn.jsdelivr.net');
    expect(screen.getByText('Chart.js 3.9.1 requested, 4.6.2 provided')).toBeInTheDocument();
  });
});
