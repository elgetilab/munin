import { act, fireEvent, render, screen } from '@testing-library/react';
import type { SSEEvent } from '../../lib/types';
import type { AudioLoader, AudioQueueEvents } from '../../lib/voice/audioQueue';
import { _resetAudioForTests } from '../../lib/voice/audioQueue';
import type { CallDeps } from '../../lib/voice/callSession';
import type { VadHandlers } from '../../lib/voice/vad';
import { CallView } from './CallView';
import { useChatStore, _resetChatStoreForTests } from '../../stores/chatStore';

vi.mock('../../lib/voice/vad', () => ({ micVadFactory: () => async () => { throw new Error('real VAD in a test'); } }));

function harness(extra: Partial<CallDeps> = {}) {
  let handlers!: VadHandlers;
  let emit!: (e: SSEEvent) => void;
  let finish!: () => void;
  const queue = { loaders: [] as AudioLoader[], busy: false, events: {} as AudioQueueEvents, stop: vi.fn() };
  const vad = { start: vi.fn(async () => {}), pause: vi.fn(async () => {}), destroy: vi.fn(async () => {}) };
  const sendTurn = vi.fn((_text: string, onEvent: (e: SSEEvent) => void) => {
    emit = onEvent;
    return new Promise<void>(r => { finish = r; });
  });
  const cancelTurn = vi.fn();
  const onClose = vi.fn();
  const deps: Partial<CallDeps> = {
    createVad: async h => { handlers = h; return vad; },
    transcribe: vi.fn(async () => ({ text: 'What is EPR?' })),
    speak: vi.fn(async () => new ArrayBuffer(8)),
    createQueue: events => {
      queue.events = events;
      return {
        get busy() { return queue.busy; },
        enqueue: (l: AudioLoader) => {
          queue.loaders.push(l);
          if (!queue.busy) { queue.busy = true; events.onPlayingChange?.(true); }
        },
        stop: () => { queue.stop(); queue.busy = false; },
      };
    },
    ...extra,
  };
  const view = render(<CallView sendTurn={sendTurn} cancelTurn={cancelTurn} onClose={onClose} deps={deps} />);
  return {
    view, vad, sendTurn, cancelTurn, onClose, queue,
    speechStart: () => act(() => handlers.onSpeechStart()),
    get handlers() { return handlers; },
    speechEnd: async () => { await act(async () => { handlers.onSpeechEnd(new Float32Array(1600)); }); },
    emit: (e: SSEEvent) => act(() => emit(e)),
    finish: async () => { await act(async () => finish()); },
    drain: () => act(() => { queue.busy = false; queue.events.onDrain?.(); }),
  };
}

const stateText = () => screen.getByTestId('call-state').textContent;

describe('CallView', () => {
  const wakeRelease = vi.fn(async () => {});
  const wakeRequest = vi.fn(async () => ({ release: wakeRelease }));

  beforeEach(() => {
    _resetAudioForTests();
    wakeRelease.mockClear();
    wakeRequest.mockClear();
    Object.defineProperty(navigator, 'wakeLock', { value: { request: wakeRequest }, configurable: true });
  });

  it('runs a turn: listening, transcribing, thinking, speaking, listening', async () => {
    const t = harness();
    expect(await screen.findByText('Listening')).toBeInTheDocument();
    expect(wakeRequest).toHaveBeenCalledWith('screen');

    await t.speechEnd();
    expect(t.sendTurn).toHaveBeenCalledWith('What is EPR?', expect.any(Function));
    expect(stateText()).toBe('Thinking');
    expect(screen.getByText('What is EPR?')).toBeInTheDocument();

    t.emit({ type: 'token', data: { content: 'EPR is electron paramagnetic resonance. It ' } });
    expect(stateText()).toBe('Speaking');
    await t.finish();
    expect(t.queue.loaders).toHaveLength(2);
    t.drain();
    expect(stateText()).toBe('Listening');
  });

  it('barge-in cancels the turn through the chat', async () => {
    const t = harness();
    await screen.findByText('Listening');
    await t.speechEnd();
    t.emit({ type: 'token', data: { content: 'A long answer starts. And' } });
    expect(stateText()).toBe('Speaking');
    t.speechStart();
    expect(t.cancelTurn).toHaveBeenCalledTimes(1);
    expect(t.queue.stop).toHaveBeenCalled();
    expect(stateText()).toBe('Listening');
  });

  it('mutes and unmutes the microphone', async () => {
    const t = harness();
    await screen.findByText('Listening');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Mute' })); });
    expect(t.vad.pause).toHaveBeenCalled();
    expect(stateText()).toBe('Muted');
    expect(screen.getByRole('button', { name: 'Unmute' })).toHaveAttribute('aria-pressed', 'true');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Unmute' })); });
    expect(stateText()).toBe('Listening');
  });

  it('moves focus to End call, and Escape closes the side panel', async () => {
    const t = harness();
    await screen.findByText('Listening');
    expect(screen.getByRole('button', { name: 'End call' })).toHaveFocus();
    expect(screen.getByTestId('call-view')).not.toHaveAttribute('role', 'dialog');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(t.onClose).toHaveBeenCalledTimes(1);
  });

  it('is a modal dialog on a phone, and Escape closes it', async () => {
    const matchMedia = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query.includes('48rem'), media: query,
      addEventListener: () => {}, removeEventListener: () => {},
    })) as unknown as typeof window.matchMedia;
    try {
      const t = harness();
      await screen.findByText('Listening');
      const view = screen.getByRole('dialog', { name: 'Voice call' });
      expect(view).toHaveAttribute('aria-modal', 'true');
      expect(screen.getByRole('button', { name: 'End call' })).toHaveFocus();
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(t.onClose).toHaveBeenCalledTimes(1);
    } finally {
      window.matchMedia = matchMedia;
    }
  });

  it('end call closes, and unmounting releases the microphone and the wake lock', async () => {
    const t = harness();
    await screen.findByText('Listening');
    fireEvent.click(screen.getByRole('button', { name: 'End call' }));
    expect(t.onClose).toHaveBeenCalledTimes(1);
    t.view.unmount();
    await act(async () => {});
    expect(t.vad.destroy).toHaveBeenCalled();
    expect(wakeRelease).toHaveBeenCalled();
  });

  it('shows live words greyed while speaking, then the final transcript', async () => {
    vi.useFakeTimers();
    try {
      const h = harness({ transcribePartial: vi.fn(async () => 'What is') });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      await act(async () => {
        h.handlers.onSpeechBegin?.();
        for (let i = 0; i < 20; i++) h.handlers.onFrame?.(new Float32Array(512).fill(0.1));
        await vi.advanceTimersByTimeAsync(700);
      });
      expect(screen.getByTestId('call-partial').textContent).toBe('What is');
      await act(async () => {
        h.handlers.onSpeechEnd(new Float32Array(1600));
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.queryByTestId('call-partial')).toBeNull();
      expect(screen.getByText('What is EPR?')).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits with a spoken turn while an approved action runs', async () => {
    useChatStore.setState({ actionsPoll: true });
    try {
      const h = harness();
      await vi.waitFor(() => expect(stateText()).toBe('Listening'));
      await h.speechEnd();
      await act(() => new Promise(r => setTimeout(r, 250)));
      expect(h.sendTurn).not.toHaveBeenCalled();
      act(() => useChatStore.setState({ actionsPoll: false }));
      await vi.waitFor(() => expect(h.sendTurn).toHaveBeenCalledTimes(1));
    } finally {
      _resetChatStoreForTests();
    }
  });
});
