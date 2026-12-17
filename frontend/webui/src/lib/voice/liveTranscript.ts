/**
 * Live words while speaking (VOICE-MODE-PLAN.md, phase 3b).
 *
 * Parakeet is not a streaming model, but it transcribes a few seconds of audio
 * in a fraction of a second, so while someone speaks the audio heard so far is
 * re-sent every PARTIAL_INTERVAL_MS and each result replaces the last one on
 * screen. The final transcript is still made once, from the whole utterance,
 * by the caller; nothing here is ever sent as a message.
 *
 * - At most one snapshot is in flight; a tick with nothing new is skipped.
 * - Past PARTIAL_WINDOW_AFTER_S only the last PARTIAL_WINDOW_S are sent, so
 *   each pass stays fast; the text then starts with an ellipsis.
 * - A reply that arrives after stop() (or after the next begin()) is dropped.
 * - Any error (the service answers 429 when busy) just skips that tick.
 */

import { encodeWav, TARGET_RATE } from './wav';

export const PARTIAL_INTERVAL_MS = 700;
export const PARTIAL_WINDOW_AFTER_S = 20;
export const PARTIAL_WINDOW_S = 15;
/** Less than this much audio is not worth a request. */
export const PARTIAL_MIN_S = 0.4;

/** Sends a WAV snapshot; resolves to the text, or null to skip. */
export type PartialSend = (wav: Blob, signal: AbortSignal) => Promise<string | null>;

/**
 * Where the audio comes from: `size()` grows as audio arrives (any unit), and
 * `read()` returns everything heard so far as 16 kHz mono samples, or null when
 * it cannot be read yet.
 */
export interface PartialSource {
  size(): number;
  read(): Promise<Float32Array | null>;
}

/** The part of `samples` (16 kHz) a snapshot sends, and whether it was cut. */
export function partialWindow(samples: Float32Array): { samples: Float32Array; clipped: boolean } {
  if (samples.length <= PARTIAL_WINDOW_AFTER_S * TARGET_RATE) return { samples, clipped: false };
  return { samples: samples.subarray(samples.length - PARTIAL_WINDOW_S * TARGET_RATE), clipped: true };
}

/** 16 kHz frames pushed one by one (call mode's VAD frames). */
export class FrameBuffer implements PartialSource {
  private frames: Float32Array[] = [];
  private length = 0;

  push(frame: Float32Array): void {
    // vad-web may reuse its frame buffer, so keep a copy.
    this.frames.push(frame.slice());
    this.length += frame.length;
  }

  clear(): void {
    this.frames = [];
    this.length = 0;
  }

  size(): number {
    return this.length;
  }

  async read(): Promise<Float32Array | null> {
    if (!this.length) return null;
    const out = new Float32Array(this.length);
    let at = 0;
    for (const f of this.frames) {
      out.set(f, at);
      at += f.length;
    }
    return out;
  }
}

export class LiveTranscriber {
  private timer: ReturnType<typeof setInterval> | null = null;
  private inFlight: AbortController | null = null;
  private source: PartialSource | null = null;
  private sentSize = 0;
  // Bumped by begin() and stop(), so a late reply for an old utterance is dropped.
  private generation = 0;

  private readonly send: PartialSend;
  private readonly onText: (text: string) => void;
  private readonly intervalMs: number;

  constructor(send: PartialSend, onText: (text: string) => void, intervalMs = PARTIAL_INTERVAL_MS) {
    this.send = send;
    this.onText = onText;
    this.intervalMs = intervalMs;
  }

  get running(): boolean {
    return this.timer !== null;
  }

  /** Starts snapshotting `source` (a new utterance). */
  begin(source: PartialSource): void {
    this.stop();
    this.source = source;
    this.timer = setInterval(() => void this.tick(), this.intervalMs);
  }

  /** Stops the timer and drops any reply still on its way. */
  stop(): void {
    this.generation++;
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
    this.inFlight?.abort();
    this.inFlight = null;
    this.source = null;
    this.sentSize = 0;
  }

  /** One snapshot; exported through the class for tests. */
  async tick(): Promise<void> {
    const source = this.source;
    if (!source || this.inFlight) return;
    const size = source.size();
    if (size === this.sentSize) return;
    const generation = this.generation;
    const controller = new AbortController();
    this.inFlight = controller;
    try {
      const audio = await source.read();
      if (generation !== this.generation || !audio || audio.length < PARTIAL_MIN_S * TARGET_RATE) return;
      this.sentSize = size;
      const { samples, clipped } = partialWindow(audio);
      const text = (await this.send(encodeWav(samples, TARGET_RATE), controller.signal))?.trim();
      if (generation !== this.generation || !text) return;
      this.onText(clipped ? `… ${text}` : text);
    } catch {
      // Busy (429), aborted or unreadable: this tick is skipped.
    } finally {
      if (this.inFlight === controller) this.inFlight = null;
    }
  }
}
