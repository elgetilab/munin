/**
 * WAV encoding for the transcribe endpoint: float samples in, a 16 kHz mono
 * PCM16 WAV out. Parakeet wants 16 kHz; sending it already at that rate keeps
 * uploads small (32 KB per second).
 */

export const TARGET_RATE = 16000;

/** Averages channels into one. */
export function downmix(channels: Float32Array[]): Float32Array {
  if (channels.length === 1) return channels[0];
  const out = new Float32Array(channels[0]?.length ?? 0);
  for (const ch of channels) {
    for (let i = 0; i < out.length; i++) out[i] += ch[i] / channels.length;
  }
  return out;
}

/**
 * Changes the sample rate. Downsampling averages each output sample's window
 * of input (a box filter, enough against aliasing for speech); upsampling
 * interpolates linearly.
 */
export function resample(input: Float32Array, fromRate: number, toRate = TARGET_RATE): Float32Array {
  if (fromRate === toRate) return input.slice();
  const outLength = Math.round(input.length * toRate / fromRate);
  const out = new Float32Array(outLength);
  const ratio = fromRate / toRate;
  if (ratio > 1) {
    for (let i = 0; i < outLength; i++) {
      const start = Math.floor(i * ratio);
      const end = Math.min(input.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let sum = 0;
      for (let j = start; j < end; j++) sum += input[j];
      out[i] = sum / (end - start);
    }
  } else {
    for (let i = 0; i < outLength; i++) {
      const pos = i * ratio;
      const j = Math.floor(pos);
      const next = Math.min(j + 1, input.length - 1);
      out[i] = input[j] + (input[next] - input[j]) * (pos - j);
    }
  }
  return out;
}

/** A 16 kHz mono PCM16 WAV of `samples` (values in -1..1, recorded at `sampleRate`). */
export function encodeWav(samples: Float32Array, sampleRate: number): Blob {
  const pcm = resample(samples, sampleRate, TARGET_RATE);
  const buffer = new ArrayBuffer(44 + pcm.length * 2);
  const view = new DataView(buffer);
  const ascii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  ascii(0, 'RIFF');
  view.setUint32(4, 36 + pcm.length * 2, true);
  ascii(8, 'WAVE');
  ascii(12, 'fmt ');
  view.setUint32(16, 16, true);            // fmt chunk size
  view.setUint16(20, 1, true);             // PCM
  view.setUint16(22, 1, true);             // mono
  view.setUint32(24, TARGET_RATE, true);
  view.setUint32(28, TARGET_RATE * 2, true); // byte rate
  view.setUint16(32, 2, true);             // block align
  view.setUint16(34, 16, true);            // bits per sample
  ascii(36, 'data');
  view.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

/** encodeWav for a decoded AudioBuffer, any channel count. */
export function audioBufferToWav(audio: AudioBuffer, maxSeconds?: number): Blob {
  // At most this many frames, so a clip stopped a moment late still fits the limit.
  const frames = maxSeconds === undefined ? audio.length : Math.min(audio.length, Math.floor(maxSeconds * audio.sampleRate));
  const channels: Float32Array[] = [];
  for (let c = 0; c < audio.numberOfChannels; c++) channels.push(audio.getChannelData(c).subarray(0, frames));
  return encodeWav(downmix(channels), audio.sampleRate);
}
