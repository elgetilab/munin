/**
 * Voice activity detection for call mode: Silero (v5) in the browser through
 * @ricky0123/vad-web. The model, the audio worklet and the onnxruntime wasm
 * are served from the app's own origin (vite.config.ts copies them into the
 * build under a versioned folder), never from a CDN. The library is imported
 * on demand, so it only loads when a call starts.
 */

import { appUrl } from '../base';
import { MIC_CONSTRAINTS } from './recorder';

// The folder is set by vite.config.ts; it is absent under vitest, where the
// VAD is mocked anyway.
export const VAD_ASSET_BASE = appUrl(`/${
  (import.meta.env.VITE_VAD_ASSET_DIR as string | undefined) ?? 'vad/'
}`);

export interface VadHandlers {
  /** Speech has gone on long enough to count (not a click or a cough). */
  onSpeechStart: () => void;
  /** Speech ended; 16 kHz mono samples of what was said. */
  onSpeechEnd: (audio: Float32Array) => void;
  /** Live words (phase 3b): the first speech frame, before it is known to count. */
  onSpeechBegin?: () => void;
  /** Every processed 16 kHz frame, speech or not. */
  onFrame?: (frame: Float32Array) => void;
  /** What began was too short to count (no onSpeechEnd follows). */
  onMisfire?: () => void;
}

export interface VadHandle {
  /** Opens the microphone (again) and listens. */
  start(): Promise<void>;
  /** Stops listening and releases the microphone. */
  pause(): Promise<void>;
  destroy(): Promise<void>;
}

export type VadFactory = (handlers: VadHandlers) => Promise<VadHandle>;

const stopTracks = (stream: MediaStream) => stream.getTracks().forEach(t => t.stop());

/**
 * Builds a detector on `audioContext` (made during the tap that opened the
 * call, so iOS lets it run). The caller closes the context after destroy().
 *
 * destroy() may come while start() still waits for the microphone (the
 * permission prompt is open). vad-web cannot be destroyed then, so the
 * microphone is opened here: a stream that arrives after destroy() is stopped
 * at once and start() fails, and destroy() or a failed start() stops every
 * stream this detector opened.
 */
export function micVadFactory(audioContext?: AudioContext | null): VadFactory {
  return async handlers => {
    const { MicVAD } = await import('@ricky0123/vad-web');
    let destroyed = false;
    const streams = new Set<MediaStream>();
    const releaseAll = () => {
      streams.forEach(stopTracks);
      streams.clear();
    };
    const openMic = async () => {
      const stream = await navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS);
      if (destroyed) {
        stopTracks(stream);
        throw new DOMException('The call ended while the microphone was opening.', 'AbortError');
      }
      streams.add(stream);
      return stream;
    };
    const vad = await MicVAD.new({
      model: 'v5',
      baseAssetPath: VAD_ASSET_BASE,
      onnxWASMBasePath: VAD_ASSET_BASE,
      audioContext: audioContext ?? undefined,
      startOnLoad: false,
      // About one second of quiet ends a turn (plan, phase 3).
      redemptionMs: 1000,
      minSpeechMs: 300,
      ortConfig: ort => {
        ort.env.logLevel = 'error';
        // Threads need cross-origin isolation, which the app does not have.
        ort.env.wasm.numThreads = 1;
      },
      onSpeechRealStart: handlers.onSpeechStart,
      onSpeechEnd: handlers.onSpeechEnd,
      onSpeechStart: () => handlers.onSpeechBegin?.(),
      onFrameProcessed: (_probabilities, frame) => handlers.onFrame?.(frame),
      onVADMisfire: () => handlers.onMisfire?.(),
      getStream: openMic,
      resumeStream: openMic,
      pauseStream: async stream => {
        stopTracks(stream);
        streams.delete(stream);
      },
    });
    return {
      start: async () => {
        try {
          await vad.start();
        } catch (e) {
          releaseAll();
          throw e;
        }
      },
      pause: () => vad.pause(),
      destroy: async () => {
        destroyed = true;
        try {
          await vad.destroy();
        } finally {
          releaseAll();
        }
      },
    };
  };
}
