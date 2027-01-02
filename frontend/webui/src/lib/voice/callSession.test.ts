import type { SSEEvent } from '../types';
import type { AudioLoader, AudioQueueEvents } from './audioQueue';
import { _resetAudioForTests, claimPlayback } from './audioQueue';
import { _setPacksForTests } from '../installation';
import { BUSY_MESSAGE, BUSY_WAIT_MS, CallSession, HOLD_INTERVAL_MS, HOLDING_LINES, type CallDeps, type SpeechQueue } from './callSession';
import type { VadHandlers } from './vad';

/** A queue that records what it was given; the test plays and drains it. */
class FakeQueue implements SpeechQueue {
  loaders: AudioLoader[] = [];
  stops = 0;
  busy = false;
  events: AudioQueueEvents;
  constructor(events: AudioQueueEvents) {
    this.events = events;
  }
  enqueue(loader: AudioLoader) {
    this.loaders.push(loader);
    if (!this.busy) {
      this.busy = true;
      this.events.onPlayingChange?.(true);
    }
  }
  stop() {
    this.stops++;
    this.loaders = [];
    this.busy = false;
  }
  drain() {
    this.busy = false;
    this.events.onPlayingChange?.(false);
    this.events.onDrain?.();
  }
  /** Runs every loader, as playback would, and returns what was spoken. */
  async spoken(): Promise<string[]> {
    const out = await Promise.all(this.loaders.map(l => l(new AbortController().signal)));
    return out.map(b => (b ? new TextDecoder().decode(b) : ''));
  }
}

const flush = () => new Promise(r => setTimeout(r, 0));

function setup(overrides: Partial<CallDeps> = {}) {
  let handlers!: VadHandlers;
  const vad = { start: vi.fn(async () => {}), pause: vi.fn(async () => {}), destroy: vi.fn(async () => {}) };
  let queue!: FakeQueue;
  let emit!: (e: SSEEvent) => void;
  let finishTurn!: () => void;
  let now = 100_000;
  const deps: CallDeps = {
    createVad: vi.fn(async h => { handlers = h; return vad; }),
    transcribe: vi.fn(async () => ({ text: 'Was ist ein EPR-Spektrum?' })),
    speak: vi.fn(async (text: string, lang: string) => new TextEncoder().encode(`${lang}:${text}`).buffer as ArrayBuffer),
    sendTurn: vi.fn((_text: string, onEvent: (e: SSEEvent) => void) => {
      emit = onEvent;
      return new Promise<void>(resolve => { finishTurn = resolve; });
    }),
    cancelTurn: vi.fn(),
    createQueue: events => (queue = new FakeQueue(events)),
    now: () => now,
    ...overrides,
  };
  const session = new CallSession(deps);
  return {
    session,
    deps,
    vad,
    get handlers() { return handlers; },
    get queue() { return queue; },
    emit: (e: SSEEvent) => emit(e),
    finishTurn: () => finishTurn(),
    advance: (ms: number) => { now += ms; },
  };
}

const token = (content: string): SSEEvent => ({ type: 'token', data: { content } });
const toolCall: SSEEvent = { type: 'tool_call', data: { id: 't1', name: 'paper_search', arguments: {} } };
const speech = () => new Float32Array(16000);

describe('CallSession', () => {
  beforeEach(() => _resetAudioForTests());

  it('goes listening -> transcribing -> thinking -> speaking -> listening', async () => {
    const t = setup();
    await t.session.start();
    expect(t.session.state.state).toBe('listening');
    expect(t.vad.start).toHaveBeenCalled();

    t.handlers.onSpeechEnd(speech());
    expect(t.session.state.state).toBe('transcribing');
    await flush();
    expect(t.deps.transcribe).toHaveBeenCalledWith(expect.any(Blob));
    expect(t.deps.sendTurn).toHaveBeenCalledWith('Was ist ein EPR-Spektrum?', expect.any(Function));
    expect(t.session.state).toMatchObject({ state: 'thinking', transcript: 'Was ist ein EPR-Spektrum?' });

    t.emit(token('Ein EPR-Spektrum zeigt, z. B. '));
    expect(t.queue.loaders).toHaveLength(0);
    t.emit(token('bei 9,5 GHz, die Absorption. Mehr'));
    expect(t.session.state.state).toBe('speaking');
    t.emit(token(' steht im Chat.'));
    t.finishTurn();
    await flush();
    // The transcript was German, so the answer is spoken in German.
    expect(await t.queue.spoken()).toEqual([
      'de:Ein EPR-Spektrum zeigt, z. B. bei 9,5 GHz, die Absorption.',
      'de:Mehr steht im Chat.',
    ]);
    expect(t.session.state.state).toBe('speaking');
    t.queue.drain();
    expect(t.session.state.state).toBe('listening');
  });

  it('goes back to listening when nothing was said', async () => {
    const t = setup({ transcribe: vi.fn(async () => ({ text: '  ' })) });
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    expect(t.deps.sendTurn).not.toHaveBeenCalled();
    expect(t.session.state.state).toBe('listening');
  });

  it('shows a failed transcription and keeps listening', async () => {
    const t = setup({ transcribe: vi.fn(async () => { throw new Error('Transcription failed. Please try again.'); }) });
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    expect(t.session.state).toMatchObject({ state: 'listening', error: 'Transcription failed. Please try again.' });
  });

  it('barge-in stops the audio and cancels the turn, and ignores its later tokens', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    t.emit(token('First sentence here. '));
    t.emit(token('Second one. '));
    expect(t.session.state.state).toBe('speaking');

    t.handlers.onSpeechStart();
    expect(t.queue.stops).toBeGreaterThan(0);
    expect(t.deps.cancelTurn).toHaveBeenCalledTimes(1);
    expect(t.session.state.state).toBe('listening');

    t.emit(token('Late token. More. '));
    t.finishTurn();
    await flush();
    expect(t.queue.loaders).toHaveLength(0);
    expect(t.session.state.state).toBe('listening');
  });

  it('barge-in while thinking cancels too; speech while listening does not', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechStart();
    expect(t.deps.cancelTurn).not.toHaveBeenCalled();
    t.handlers.onSpeechEnd(speech());
    await flush();
    expect(t.session.state.state).toBe('thinking');
    t.handlers.onSpeechStart();
    expect(t.deps.cancelTurn).toHaveBeenCalledTimes(1);
  });

  it('says nothing about papers where there are no tools for them', async () => {
    _setPacksForTests([]);
    try {
      const t = setup({ transcribe: vi.fn(async () => ({ text: 'Find pages about the spectrum please' })) });
      await t.session.start();
      t.handlers.onSpeechEnd(speech());
      await flush();
      for (let i = 0; i < 3; i++) {
        t.emit(toolCall);
        t.queue.drain();
        t.advance(HOLD_INTERVAL_MS);
      }
      const [first, , last] = HOLDING_LINES.en;
      expect(await t.queue.spoken()).toEqual([first, last, first].map(l => `en:${l}`));
    } finally {
      _setPacksForTests(null);
    }
  });

  it('speaks a holding line on tool events, at most every 8 s, only when quiet', async () => {
    const t = setup({ transcribe: vi.fn(async () => ({ text: 'Find papers about the spectrum please' })) });
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();

    t.emit({ type: 'routing', data: { profile: 'research', pin: null, method: 'router' } });
    expect(t.queue.loaders).toHaveLength(0); // routing alone stays quiet

    t.emit(toolCall);
    expect(t.queue.loaders).toHaveLength(1);
    t.queue.drain();
    expect(t.session.state.state).toBe('thinking');
    t.emit(toolCall);
    expect(t.queue.loaders).toHaveLength(1); // within 8 s
    t.advance(HOLD_INTERVAL_MS);
    t.emit(toolCall);
    expect(t.queue.loaders).toHaveLength(2);
    expect(await t.queue.spoken()).toEqual([`en:${HOLDING_LINES.en[0]}`, `en:${HOLDING_LINES.en[1]}`]);
    t.queue.drain();

    // Narration before a tool call is spoken at once and stands in for the holding line.
    t.advance(HOLD_INTERVAL_MS);
    t.emit(token('Let me check the database'));
    t.emit(toolCall);
    expect(t.queue.loaders).toHaveLength(3);
    expect((await t.queue.spoken())[2]).toBe('en:Let me check the database');
  });

  it('fetches each holding line once and replays a copy', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    for (let i = 0; i < 4; i++) {
      t.emit(toolCall);
      t.queue.drain();
      t.advance(HOLD_INTERVAL_MS);
    }
    const spoken = await t.queue.spoken();
    expect(spoken[0]).toBe(spoken[3]);
    expect(t.deps.speak).toHaveBeenCalledTimes(3);
  });

  it('answer_revised changes nothing', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    t.emit({ type: 'answer_revised', data: { content: 'Revised.' } });
    expect(t.queue.loaders).toHaveLength(0);
    expect(t.session.state.state).toBe('thinking');
  });

  it('mute pauses the microphone and ignores speech', async () => {
    const t = setup();
    await t.session.start();
    await t.session.setMuted(true);
    expect(t.vad.pause).toHaveBeenCalled();
    t.handlers.onSpeechEnd(speech());
    await flush();
    expect(t.deps.transcribe).not.toHaveBeenCalled();
    await t.session.setMuted(false);
    expect(t.vad.start).toHaveBeenCalledTimes(2);
  });

  it('end() stops audio and releases the microphone, but lets the turn finish in the chat', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    t.session.end();
    expect(t.vad.destroy).toHaveBeenCalled();
    expect(t.queue.stops).toBeGreaterThan(0);
    expect(t.deps.cancelTurn).not.toHaveBeenCalled();
    expect(t.session.state.state).toBe('ended');
    t.emit(token('Ignored now. '));
    expect(t.queue.loaders).toHaveLength(0);
  });

  it('says so when the microphone is refused', async () => {
    const t = setup({ createVad: vi.fn(async () => { throw new DOMException('no', 'NotAllowedError'); }) });
    await t.session.start();
    expect(t.session.state.state).toBe('error');
    expect(t.session.state.error).toMatch(/denied/);
  });

  it('a start that resolves after end() releases its detector (StrictMode remount)', async () => {
    const t = setup();
    const first = t.session.start();
    t.session.end();
    const second = t.session.start();
    await Promise.all([first, second]);
    expect(t.vad.destroy).toHaveBeenCalledTimes(1);
    expect(t.session.state.state).toBe('listening');
  });

  it('a call ended while the microphone opens stays ended once it opens', async () => {
    const t = setup();
    let allow!: () => void;
    t.vad.start.mockImplementationOnce(() => new Promise<void>(r => { allow = r; }));
    const starting = t.session.start();
    await flush();
    t.session.end();
    expect(t.vad.destroy).toHaveBeenCalledTimes(1);
    allow();
    await starting;
    expect(t.session.state.state).toBe('ended');
  });

  it('releases the detector when it fails to start', async () => {
    const t = setup();
    t.vad.start.mockRejectedValueOnce(new Error('worklet 404'));
    await t.session.start();
    expect(t.session.state.state).toBe('error');
    expect(t.vad.destroy).toHaveBeenCalledTimes(1);
  });

  it('waits for a turn the chat is already running before sending', async () => {
    let busy = true;
    const t = setup({ isBusy: () => busy });
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    expect(t.deps.sendTurn).not.toHaveBeenCalled();
    busy = false;
    await new Promise(r => setTimeout(r, 150));
    expect(t.deps.sendTurn).toHaveBeenCalledTimes(1);
  });

  it('does not send alongside a chat turn that keeps running', async () => {
    vi.useFakeTimers();
    try {
      const t = setup({ isBusy: () => true });
      await t.session.start();
      t.handlers.onSpeechEnd(speech());
      await vi.advanceTimersByTimeAsync(BUSY_WAIT_MS + 200);
      expect(t.deps.sendTurn).not.toHaveBeenCalled();
      expect(t.session.state.state).toBe('listening');
      expect(t.session.state.error).toBe(BUSY_MESSAGE);
    } finally {
      vi.useRealTimers();
    }
  });

  it('a read-aloud silences the rest of the answer until the next turn', async () => {
    const t = setup();
    await t.session.start();
    t.handlers.onSpeechEnd(speech());
    await flush();
    t.emit(token('First sentence here. The second '));
    expect(t.session.state.state).toBe('speaking');
    claimPlayback(() => {});
    expect(t.session.state.state).toBe('thinking');
    t.emit(token('sentence goes on. And a third '));
    expect(t.queue.loaders).toHaveLength(0);
    t.finishTurn();
    await flush();
    expect(t.session.state.state).toBe('listening');
    expect(t.queue.loaders).toHaveLength(0);
  });

  describe('live words', () => {
    const frame = () => new Float32Array(512).fill(0.1);
    const feed = (t: ReturnType<typeof setup>, n: number) => {
      for (let i = 0; i < n; i++) t.handlers.onFrame?.(frame());
    };

    it('shows the words heard so far, then the final transcript replaces them', async () => {
      vi.useFakeTimers();
      try {
        const transcribePartial = vi.fn(async () => 'Was ist');
        const t = setup({ transcribePartial });
        await t.session.start();
        t.handlers.onSpeechBegin?.();
        feed(t, 20); // 0.64 s
        await vi.advanceTimersByTimeAsync(700);
        expect(transcribePartial).toHaveBeenCalledTimes(1);
        expect(t.session.state.partial).toBe('Was ist');

        t.handlers.onSpeechEnd(speech());
        expect(t.session.state.partial).toBe('Was ist'); // stays while the final pass runs
        await vi.advanceTimersByTimeAsync(0);
        expect(t.session.state.transcript).toBe('Was ist ein EPR-Spektrum?');
        expect(t.session.state.partial).toBe('');
        await vi.advanceTimersByTimeAsync(2100);
        expect(transcribePartial).toHaveBeenCalledTimes(1); // stopped at speech end
      } finally {
        vi.useRealTimers();
      }
    });

    it('ignores frames outside an utterance and clears on a misfire', async () => {
      vi.useFakeTimers();
      try {
        const transcribePartial = vi.fn(async () => 'äh');
        const t = setup({ transcribePartial });
        await t.session.start();
        feed(t, 40);
        await vi.advanceTimersByTimeAsync(1400);
        expect(transcribePartial).not.toHaveBeenCalled();

        t.handlers.onSpeechBegin?.();
        feed(t, 20);
        await vi.advanceTimersByTimeAsync(700);
        expect(t.session.state.partial).toBe('äh');
        t.handlers.onMisfire?.();
        expect(t.session.state.partial).toBe('');
        feed(t, 20);
        await vi.advanceTimersByTimeAsync(1400);
        expect(transcribePartial).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('stops and clears on mute and on hang-up', async () => {
      vi.useFakeTimers();
      try {
        const transcribePartial = vi.fn(async () => 'hallo');
        const t = setup({ transcribePartial });
        await t.session.start();
        t.handlers.onSpeechBegin?.();
        feed(t, 20);
        await vi.advanceTimersByTimeAsync(700);
        expect(t.session.state.partial).toBe('hallo');
        await t.session.setMuted(true);
        expect(t.session.state.partial).toBe('');

        await t.session.setMuted(false);
        t.handlers.onSpeechBegin?.();
        feed(t, 20);
        await vi.advanceTimersByTimeAsync(700);
        expect(t.session.state.partial).toBe('hallo');
        t.session.end();
        expect(t.session.state.partial).toBe('');
        await vi.advanceTimersByTimeAsync(2100);
        expect(transcribePartial).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    });

    it('shows nothing live without a partial transcriber', async () => {
      const t = setup();
      await t.session.start();
      t.handlers.onSpeechBegin?.();
      feed(t, 40);
      expect(t.session.state.partial).toBe('');
    });
  });
});
