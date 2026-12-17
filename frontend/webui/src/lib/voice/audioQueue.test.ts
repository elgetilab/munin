import { AudioQueue, claimPlayback, releasePlayback, _resetAudioForTests } from './audioQueue';

/** A stand-in AudioContext: "decoding" keeps the text, playing waits for end(). */
class FakeAudioContext {
  played: string[] = [];
  sources: { label: string; stopped: boolean; end: () => void }[] = [];
  state = 'running';
  destination = {};

  async decodeAudioData(bytes: ArrayBuffer) {
    return { label: new TextDecoder().decode(bytes) };
  }

  createBufferSource() {
    const node = {
      buffer: null as { label: string } | null,
      onended: null as (() => void) | null,
      connect: () => {},
      start: () => {
        const entry = { label: node.buffer!.label, stopped: false, end: () => node.onended?.() };
        this.played.push(entry.label);
        this.sources.push(entry);
      },
      stop: () => {
        const last = this.sources[this.sources.length - 1];
        if (last) last.stopped = true;
      },
    };
    return node;
  }

  /** Ends the sound that is playing now. */
  finishCurrent(): void {
    this.sources[this.sources.length - 1]?.end();
  }
}

const enc = (s: string) => new TextEncoder().encode(s).buffer as ArrayBuffer;

/** A loader that resolves when the test says so. */
function deferredLoader(label: string) {
  let resolve!: (v: ArrayBuffer | null) => void;
  const calls: AbortSignal[] = [];
  const loader = (signal: AbortSignal) => {
    calls.push(signal);
    return new Promise<ArrayBuffer | null>(r => { resolve = r; });
  };
  return { loader, calls, ready: (value: ArrayBuffer | null = enc(label)) => resolve(value) };
}

const flush = () => new Promise(r => setTimeout(r, 0));

describe('AudioQueue', () => {
  let ctx: FakeAudioContext;
  const make = (events = {}) => new AudioQueue(events, () => ctx as unknown as AudioContext);

  beforeEach(() => {
    ctx = new FakeAudioContext();
    _resetAudioForTests();
  });

  it('plays in order even when later sentences load first', async () => {
    const q = make();
    const a = deferredLoader('a');
    const b = deferredLoader('b');
    q.enqueue(a.loader);
    q.enqueue(b.loader);
    b.ready();
    await flush();
    expect(ctx.played).toEqual([]);
    a.ready();
    await flush();
    expect(ctx.played).toEqual(['a']);
    ctx.finishCurrent();
    await flush();
    expect(ctx.played).toEqual(['a', 'b']);
  });

  it('fetches one sentence ahead of playback, not the whole answer', async () => {
    const q = make();
    const loaders = ['a', 'b', 'c', 'd'].map(deferredLoader);
    for (const l of loaders) q.enqueue(l.loader);
    // Nothing plays yet: the next sentence and the one after it are fetched.
    expect(loaders.map(l => l.calls.length)).toEqual([1, 1, 0, 0]);
    loaders[0].ready();
    await flush();
    // "a" plays; "b" is the one ahead.
    expect(ctx.played).toEqual(['a']);
    expect(loaders.map(l => l.calls.length)).toEqual([1, 1, 0, 0]);
    loaders[1].ready();
    ctx.finishCurrent();
    await flush();
    expect(ctx.played).toEqual(['a', 'b']);
    expect(loaders.map(l => l.calls.length)).toEqual([1, 1, 1, 0]);
  });

  it('skips sentences with nothing to say and reports the drain', async () => {
    const onDrain = vi.fn();
    const onPlayingChange = vi.fn();
    const q = make({ onDrain, onPlayingChange });
    q.enqueue(async () => null);
    q.enqueue(async () => enc('b'));
    await flush();
    expect(ctx.played).toEqual(['b']);
    expect(q.busy).toBe(true);
    ctx.finishCurrent();
    await flush();
    expect(onDrain).toHaveBeenCalledTimes(1);
    expect(onPlayingChange.mock.calls).toEqual([[true], [false]]);
    expect(q.busy).toBe(false);
  });

  it('stop() silences playback and aborts pending fetches', async () => {
    const onDrain = vi.fn();
    const q = make({ onDrain });
    const a = deferredLoader('a');
    const b = deferredLoader('b');
    q.enqueue(a.loader);
    q.enqueue(b.loader);
    a.ready();
    await flush();
    expect(ctx.played).toEqual(['a']);
    q.stop();
    expect(ctx.sources[0].stopped).toBe(true);
    expect(b.calls[0].aborted).toBe(true);
    b.ready();
    await flush();
    expect(ctx.played).toEqual(['a']);
    expect(onDrain).not.toHaveBeenCalled();
    expect(q.busy).toBe(false);

    // Still usable afterwards.
    q.enqueue(async () => enc('c'));
    await flush();
    expect(ctx.played).toEqual(['a', 'c']);
  });

  it('reports a failed fetch and goes on', async () => {
    const onError = vi.fn();
    const q = make({ onError });
    q.enqueue(async () => { throw new Error('503'); });
    q.enqueue(async () => enc('b'));
    await flush();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(ctx.played).toEqual(['b']);
  });
});

describe('claimPlayback', () => {
  it('stops the previous owner', () => {
    _resetAudioForTests();
    const first = vi.fn();
    const second = vi.fn();
    claimPlayback(first);
    claimPlayback(second);
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).not.toHaveBeenCalled();
    releasePlayback(second);
    claimPlayback(first);
    expect(second).not.toHaveBeenCalled();
  });
});
