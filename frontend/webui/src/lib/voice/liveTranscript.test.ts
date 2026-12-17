import {
  FrameBuffer, LiveTranscriber, PARTIAL_INTERVAL_MS, PARTIAL_WINDOW_AFTER_S, PARTIAL_WINDOW_S,
  partialWindow, type PartialSend,
} from './liveTranscript';
import { TARGET_RATE } from './wav';

const flush = () => new Promise(r => setTimeout(r, 0));
const seconds = (s: number) => new Float32Array(Math.round(s * TARGET_RATE));
/** The sample count of a 16 kHz PCM16 WAV made by encodeWav (44-byte header). */
const samplesIn = (wav: Blob) => (wav.size - 44) / 2;

function source(initial = 1) {
  const buf = new FrameBuffer();
  buf.push(seconds(initial));
  return buf;
}

describe('partialWindow', () => {
  it('sends everything up to the window threshold', () => {
    const r = partialWindow(seconds(PARTIAL_WINDOW_AFTER_S));
    expect(r.clipped).toBe(false);
    expect(r.samples.length).toBe(PARTIAL_WINDOW_AFTER_S * TARGET_RATE);
  });

  it('sends only the last window past it', () => {
    const r = partialWindow(seconds(PARTIAL_WINDOW_AFTER_S + 1));
    expect(r.clipped).toBe(true);
    expect(r.samples.length).toBe(PARTIAL_WINDOW_S * TARGET_RATE);
  });
});

describe('FrameBuffer', () => {
  it('concatenates copies of the frames', async () => {
    const b = new FrameBuffer();
    const frame = new Float32Array([0.1, 0.2]);
    b.push(frame);
    frame[0] = 0.9; // vad-web may reuse its buffer
    b.push(new Float32Array([0.3]));
    expect(b.size()).toBe(3);
    expect(Array.from(await b.read() ?? [])).toEqual([0.1, 0.2, 0.3].map(Math.fround));
    b.clear();
    expect(await b.read()).toBeNull();
  });
});

describe('LiveTranscriber', () => {
  it('sends the audio so far and shows the text', async () => {
    const send = vi.fn<PartialSend>(async () => 'hallo welt');
    const onText = vi.fn();
    const live = new LiveTranscriber(send, onText);
    live.begin(source(1));
    await live.tick();
    expect(send).toHaveBeenCalledTimes(1);
    expect(samplesIn(send.mock.calls[0][0])).toBe(TARGET_RATE);
    expect(onText).toHaveBeenCalledWith('hallo welt');
    live.stop();
  });

  it('skips a tick when nothing new arrived, and resends when it did', async () => {
    const send = vi.fn<PartialSend>(async () => 'x');
    const live = new LiveTranscriber(send, () => {});
    const src = source(1);
    live.begin(src);
    await live.tick();
    await live.tick();
    expect(send).toHaveBeenCalledTimes(1);
    src.push(seconds(0.5));
    await live.tick();
    expect(send).toHaveBeenCalledTimes(2);
    live.stop();
  });

  it('does not send very short audio', async () => {
    const send = vi.fn<PartialSend>(async () => 'x');
    const live = new LiveTranscriber(send, () => {});
    live.begin(source(0.1));
    await live.tick();
    expect(send).not.toHaveBeenCalled();
    live.stop();
  });

  it('keeps at most one snapshot in flight', async () => {
    let release!: (t: string) => void;
    const send = vi.fn<PartialSend>(() => new Promise(r => { release = r; }));
    const live = new LiveTranscriber(send, () => {});
    const src = source(1);
    live.begin(src);
    const first = live.tick();
    await flush();
    src.push(seconds(0.5));
    await live.tick();
    expect(send).toHaveBeenCalledTimes(1);
    release('a');
    await first;
    const third = live.tick();
    await flush();
    expect(send).toHaveBeenCalledTimes(2);
    release('b');
    await third;
    live.stop();
  });

  it('drops a reply that arrives after stop()', async () => {
    let release!: (t: string) => void;
    const send = vi.fn<PartialSend>((_wav, signal) => new Promise(r => { release = r; void signal; }));
    const onText = vi.fn();
    const live = new LiveTranscriber(send, onText);
    live.begin(source(1));
    const pending = live.tick();
    await flush();
    live.stop();
    expect(send.mock.calls[0][1].aborted).toBe(true);
    release('too late');
    await pending;
    expect(onText).not.toHaveBeenCalled();
  });

  it('skips a busy (null) or failed snapshot without showing anything', async () => {
    const onText = vi.fn();
    const live = new LiveTranscriber(vi.fn<PartialSend>(async () => null), onText);
    live.begin(source(1));
    await live.tick();
    const failing = new LiveTranscriber(vi.fn<PartialSend>(async () => { throw new Error('429'); }), onText);
    failing.begin(source(1));
    await expect(failing.tick()).resolves.toBeUndefined();
    expect(onText).not.toHaveBeenCalled();
    live.stop();
    failing.stop();
  });

  it('marks text from a clipped window with an ellipsis', async () => {
    const send = vi.fn<PartialSend>(async () => 'the last part');
    const onText = vi.fn();
    const live = new LiveTranscriber(send, onText);
    live.begin(source(PARTIAL_WINDOW_AFTER_S + 5));
    await live.tick();
    expect(samplesIn(send.mock.calls[0][0])).toBe(PARTIAL_WINDOW_S * TARGET_RATE);
    expect(onText).toHaveBeenCalledWith('… the last part');
    live.stop();
  });

  it('ticks on its own timer while running', async () => {
    vi.useFakeTimers();
    try {
      const send = vi.fn<PartialSend>(async () => 'x');
      const live = new LiveTranscriber(send, () => {});
      const src = source(1);
      live.begin(src);
      expect(live.running).toBe(true);
      await vi.advanceTimersByTimeAsync(PARTIAL_INTERVAL_MS);
      expect(send).toHaveBeenCalledTimes(1);
      src.push(seconds(0.5));
      await vi.advanceTimersByTimeAsync(PARTIAL_INTERVAL_MS);
      expect(send).toHaveBeenCalledTimes(2);
      live.stop();
      expect(live.running).toBe(false);
      src.push(seconds(0.5));
      await vi.advanceTimersByTimeAsync(PARTIAL_INTERVAL_MS * 3);
      expect(send).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
