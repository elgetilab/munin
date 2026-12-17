/**
 * Dictation recording: MediaRecorder captures the microphone in whatever
 * format the browser records (Opus, AAC), and stop() decodes it and returns a
 * 16 kHz mono WAV for the transcribe endpoint. The microphone is released on
 * stop() and cancel().
 *
 * For live words (phase 3b) the recorder hands out its audio so far as a
 * PartialSource: it records in 500 ms slices, and read() decodes every slice
 * so far (the first one carries the container header) to 16 kHz mono. A
 * browser whose partial container will not decode just shows no live words.
 */

import { getAudioContext } from './audioQueue';
import type { PartialSource } from './liveTranscript';
import { audioBufferToWav, downmix, resample, TARGET_RATE } from './wav';

export interface Recording {
  /** Ends the recording and returns it as WAV, cut to `maxSeconds` if given. */
  stop(maxSeconds?: number): Promise<Blob>;
  /** Ends it and throws the audio away. */
  cancel(): void;
  /** The audio so far, for live words. */
  source: PartialSource;
}

/** Recording slice length; also how often new audio becomes readable. */
export const SLICE_MS = 500;

export const MIC_CONSTRAINTS: MediaStreamConstraints = {
  audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
};

export function startRecording(stream: MediaStream): Recording {
  const release = () => stream.getTracks().forEach(t => t.stop());
  if (typeof MediaRecorder === 'undefined') {
    release();
    throw new Error('This browser cannot record audio.');
  }
  const recorder = new MediaRecorder(stream);
  const chunks: Blob[] = [];
  recorder.ondataavailable = e => { if (e.data.size > 0) chunks.push(e.data); };
  recorder.start(SLICE_MS);

  const source: PartialSource = {
    size: () => chunks.length,
    read: async () => {
      const ctx = getAudioContext();
      if (!ctx || !chunks.length) return null;
      const bytes = await new Blob(chunks, { type: recorder.mimeType }).arrayBuffer();
      const audio = await ctx.decodeAudioData(bytes);
      const channels: Float32Array[] = [];
      for (let c = 0; c < audio.numberOfChannels; c++) channels.push(audio.getChannelData(c));
      return resample(downmix(channels), audio.sampleRate, TARGET_RATE);
    },
  };

  return {
    source,
    stop: maxSeconds => new Promise<Blob>((resolve, reject) => {
      recorder.onstop = async () => {
        release();
        try {
          const ctx = getAudioContext();
          if (!ctx) throw new Error('This browser cannot decode audio.');
          const bytes = await new Blob(chunks, { type: recorder.mimeType }).arrayBuffer();
          resolve(audioBufferToWav(await ctx.decodeAudioData(bytes), maxSeconds));
        } catch (e) {
          reject(e instanceof Error ? e : new Error('The recording could not be read.'));
        }
      };
      if (recorder.state === 'inactive') recorder.onstop(new Event('stop'));
      else recorder.stop();
    }),
    cancel: () => {
      recorder.onstop = null;
      if (recorder.state !== 'inactive') recorder.stop();
      release();
    },
  };
}
