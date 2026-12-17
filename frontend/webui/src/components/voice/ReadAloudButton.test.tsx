import { act, fireEvent, render, screen } from '@testing-library/react';
import { _resetAudioForTests } from '../../lib/voice/audioQueue';
import { ReadAloudButton } from './ReadAloudButton';

const { speakMock } = vi.hoisted(() => ({
  speakMock: vi.fn(async (text: string) => new TextEncoder().encode(text).buffer as ArrayBuffer),
}));
vi.mock('../../lib/voice/voiceApi', () => ({ speak: speakMock }));

/** Plays nothing; each sound ends when the test calls end(). */
function fakeContext() {
  const sources: { label: string; ended: () => void; stopped: boolean }[] = [];
  const ctx = {
    state: 'running',
    destination: {},
    resume: async () => {},
    createBuffer: () => ({}),
    decodeAudioData: async (b: ArrayBuffer) => ({ label: new TextDecoder().decode(b) }),
    createBufferSource: () => {
      const node = {
        buffer: null as { label?: string } | null,
        onended: null as (() => void) | null,
        connect: () => {},
        start: () => {
          if (node.buffer?.label) sources.push({ label: node.buffer.label, ended: () => node.onended?.(), stopped: false });
        },
        stop: () => { const s = sources[sources.length - 1]; if (s) s.stopped = true; },
      };
      return node;
    },
  };
  return { ctx, sources };
}

const BUTTON = 'btn';

describe('ReadAloudButton', () => {
  beforeEach(() => speakMock.mockClear());

  it('reads the reply sentence by sentence and returns to idle', async () => {
    const { ctx, sources } = fakeContext();
    _resetAudioForTests(ctx as unknown as AudioContext);
    render(<ReadAloudButton content="First one. Second one." className={BUTTON} />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Read aloud' })); });
    expect(speakMock).toHaveBeenCalledWith('First one.', 'auto', expect.any(AbortSignal));
    expect(screen.getByRole('button', { name: 'Stop reading aloud' })).toHaveAttribute('aria-pressed', 'true');
    expect(sources.map(s => s.label)).toEqual(['First one.']);
    await act(async () => { sources[0].ended(); });
    expect(sources.map(s => s.label)).toEqual(['First one.', 'Second one.']);
    await act(async () => { sources[1].ended(); });
    expect(screen.getByRole('button', { name: 'Read aloud' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('clicking again stops it', async () => {
    const { ctx, sources } = fakeContext();
    _resetAudioForTests(ctx as unknown as AudioContext);
    render(<ReadAloudButton content="First one. Second one." className={BUTTON} />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Read aloud' })); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Stop reading aloud' })); });
    expect(sources[0].stopped).toBe(true);
    expect(screen.getByRole('button', { name: 'Read aloud' })).toBeInTheDocument();
  });

  it('starting another reply stops this one', async () => {
    const { ctx, sources } = fakeContext();
    _resetAudioForTests(ctx as unknown as AudioContext);
    render(<><ReadAloudButton content="Reply one." className={BUTTON} /><ReadAloudButton content="Reply two." className={BUTTON} /></>);
    const [one, two] = screen.getAllByRole('button', { name: 'Read aloud' });
    await act(async () => { fireEvent.click(one); });
    await act(async () => { fireEvent.click(two); });
    expect(sources[0]).toMatchObject({ label: 'Reply one.', stopped: true });
    expect(sources[1].label).toBe('Reply two.');
    expect(screen.getAllByRole('button', { name: 'Read aloud' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Stop reading aloud' })).toHaveLength(1);
  });
});
