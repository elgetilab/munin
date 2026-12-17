import { audioBufferToWav, downmix, encodeWav, resample } from './wav';
import { guessLang } from './lang';

async function bytes(blob: Blob): Promise<DataView> {
  return new DataView(await blob.arrayBuffer());
}

const text = (view: DataView, at: number, n: number) =>
  String.fromCharCode(...Array.from({ length: n }, (_, i) => view.getUint8(at + i)));

describe('encodeWav', () => {
  it('writes a 16 kHz mono PCM16 header', async () => {
    const view = await bytes(encodeWav(new Float32Array(1600), 16000));
    expect(text(view, 0, 4)).toBe('RIFF');
    expect(text(view, 8, 4)).toBe('WAVE');
    expect(text(view, 12, 4)).toBe('fmt ');
    expect(view.getUint16(20, true)).toBe(1);      // PCM
    expect(view.getUint16(22, true)).toBe(1);      // mono
    expect(view.getUint32(24, true)).toBe(16000);
    expect(view.getUint32(28, true)).toBe(32000);
    expect(view.getUint16(34, true)).toBe(16);
    expect(text(view, 36, 4)).toBe('data');
    expect(view.getUint32(40, true)).toBe(3200);
    expect(view.getUint32(4, true)).toBe(36 + 3200);
    expect(view.byteLength).toBe(44 + 3200);
  });

  it('resamples 48 kHz and 44.1 kHz to 16 kHz', async () => {
    expect((await bytes(encodeWav(new Float32Array(48000), 48000))).getUint32(40, true)).toBe(16000 * 2);
    expect((await bytes(encodeWav(new Float32Array(44100 / 2), 44100))).getUint32(40, true)).toBe(8000 * 2);
  });

  it('clamps and scales samples', async () => {
    const view = await bytes(encodeWav(new Float32Array([0, 1, -1, 2, -2, 0.5]), 16000));
    expect([0, 1, 2, 3, 4, 5].map(i => view.getInt16(44 + i * 2, true))).toEqual([0, 32767, -32768, 32767, -32768, 16383]);
  });
});

describe('resample', () => {
  it('keeps a constant signal constant', () => {
    const out = resample(new Float32Array(480).fill(0.25), 48000);
    expect(out).toHaveLength(160);
    expect(out.every(v => Math.abs(v - 0.25) < 1e-6)).toBe(true);
  });

  it('upsamples by interpolating', () => {
    expect(Array.from(resample(new Float32Array([0, 1]), 8000))).toEqual([0, 0.5, 1, 1]);
  });

  it('averages channels on downmix', () => {
    expect(Array.from(downmix([new Float32Array([1, 0]), new Float32Array([0, 0])]))).toEqual([0.5, 0]);
  });
});

describe('guessLang', () => {
  it.each([
    ['Was ist der Unterschied zwischen den beiden Proben?', 'de'],
    ['Kannst du mir die Messung erklären', 'de'],
    ['What is the difference between the two samples?', 'en'],
    ['Show me the spectrum', 'en'],
    ['EPR', null],
  ])('%s -> %s', (input, expected) => {
    expect(guessLang(input)).toBe(expected);
  });
});

describe('audioBufferToWav', () => {
  const buffer = (seconds: number, rate: number, channels = 2) => ({
    length: seconds * rate,
    sampleRate: rate,
    numberOfChannels: channels,
    getChannelData: () => new Float32Array(seconds * rate),
  }) as unknown as AudioBuffer;

  it('cuts a clip to maxSeconds, so one stopped late still fits the limit', async () => {
    const view = await bytes(audioBufferToWav(buffer(121, 48000), 120));
    expect(view.getUint32(40, true)).toBe(120 * 16000 * 2);
  });

  it('leaves a shorter clip whole', async () => {
    const view = await bytes(audioBufferToWav(buffer(3, 44100), 120));
    expect(view.getUint32(40, true)).toBe(3 * 16000 * 2);
  });
});
