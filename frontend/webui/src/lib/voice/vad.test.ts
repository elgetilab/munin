import { micVadFactory } from './vad';

// A stand-in for vad-web's MicVAD: start() opens the stream through the
// options it was given, and destroy() throws until start() has finished,
// as vad-web 0.0.31 does.
const made: { options: Record<string, (s?: MediaStream) => Promise<MediaStream | void>> }[] = [];
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: {
    new: async (options: Record<string, (s?: MediaStream) => Promise<MediaStream | void>>) => {
      let started = false;
      let failNext: Error | null = null;
      const vad = {
        options,
        failAfterStream: (e: Error) => { failNext = e; },
        start: async () => {
          await options.getStream();
          if (failNext) throw failNext;
          started = true;
        },
        pause: async () => {},
        destroy: async () => {
          if (!started) throw new Error('MicVAD has null stream, audio context, or processor adapter');
        },
      };
      made.push(vad);
      return vad;
    },
  },
}));

function fakeStream() {
  const track = { stop: vi.fn() };
  return { stream: { getTracks: () => [track] } as unknown as MediaStream, track };
}

const handlers = { onSpeechStart: () => {}, onSpeechEnd: () => {} };

describe('micVadFactory', () => {
  let resolveMic!: (s: MediaStream) => void;
  beforeEach(() => {
    made.length = 0;
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: vi.fn(() => new Promise<MediaStream>(r => { resolveMic = r; })) },
    });
  });

  it('stops a microphone that opens after destroy(), and start() fails', async () => {
    const vad = await micVadFactory()(handlers);
    const starting = vad.start();
    // vad-web's own destroy() throws here; the wrapper still marks it destroyed.
    await vad.destroy().catch(() => {});
    const { stream, track } = fakeStream();
    resolveMic(stream);
    await expect(starting).rejects.toMatchObject({ name: 'AbortError' });
    expect(track.stop).toHaveBeenCalled();
  });

  it('stops the stream when start() fails after opening it', async () => {
    const vad = await micVadFactory()(handlers);
    (made[0] as unknown as { failAfterStream: (e: Error) => void }).failAfterStream(new Error('worklet 404'));
    const starting = vad.start();
    const { stream, track } = fakeStream();
    resolveMic(stream);
    await expect(starting).rejects.toThrow('worklet 404');
    expect(track.stop).toHaveBeenCalled();
  });

  it('destroy() after a normal start stops the microphone', async () => {
    const vad = await micVadFactory()(handlers);
    const starting = vad.start();
    const { stream, track } = fakeStream();
    resolveMic(stream);
    await starting;
    expect(track.stop).not.toHaveBeenCalled();
    await vad.destroy();
    expect(track.stop).toHaveBeenCalled();
  });
});
