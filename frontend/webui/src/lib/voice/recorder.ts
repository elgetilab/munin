/**
 * Dictation recording: MediaRecorder captures the microphone in whatever
 * format the browser records (Opus, AAC), and stop() decodes it and returns a
 * 16 kHz mono WAV for the transcribe endpoint. The microphone is released on
 * stop() and cancel().
 */

import { getAudioContext } from './audioQueue';
import { audioBufferToWav } from './wav';

export interface Recording {
  /** Ends the recording and returns it as WAV, cut to `maxSeconds` if given. */
  stop(maxSeconds?: number): Promise<Blob>;
  /** Ends it and throws the audio away. */
  cancel(): void;
}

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
  recorder.start();

  return {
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
