/**
 * Call mode's turn-taking, kept apart from React so it can be tested.
 *
 *   listening -> transcribing -> thinking -> speaking -> listening
 *
 * - Speech end: the clip is transcribed and sent as a normal chat turn with
 *   voice: true (the transcript shows as an ordinary user message).
 * - The answer streams through the sentence splitter into the audio queue,
 *   which fetches speech one sentence ahead.
 * - Barge-in: speech while Munin thinks or speaks stops the audio and cancels
 *   the turn through the chat's own Stop path.
 * - While tools run, a short holding line is spoken, at most every 8 s and
 *   only when nothing else is being said. Text written before a tool call
 *   (narration such as "Let me search") is spoken right away.
 * - answer_revised changes nothing here; the chat shows the revision.
 * - A turn the chat is already running (typed, or still finishing) is waited
 *   for, briefly; the call never sends a second turn alongside it.
 * - Starting a read-aloud silences the call's answer until the next turn.
 */

import type { SSEEvent } from '../types';
import { AudioQueue, claimPlayback, releasePlayback, type AudioLoader, type AudioQueueEvents } from './audioQueue';
import { guessLang } from './lang';
import { SentenceSplitter } from './sentenceSplitter';
import type { SpeakLang } from './voiceApi';
import type { VadFactory, VadHandle } from './vad';
import { encodeWav } from './wav';

export type CallState = 'starting' | 'listening' | 'transcribing' | 'thinking' | 'speaking' | 'ended' | 'error';

export const HOLD_INTERVAL_MS = 8000;
/** How long a transcript waits for the chat's running turn to end. */
export const BUSY_WAIT_MS = 5000;
const BUSY_POLL_MS = 100;
export const BUSY_MESSAGE = 'Munin is still answering in the chat. Speak again when it is done.';

export const HOLDING_LINES: Record<'de' | 'en', string[]> = {
  de: ['Einen Moment, ich schaue nach.', 'Ich suche gerade in der Literatur.', 'Ich bin noch dabei.'],
  en: ['One moment, let me look.', 'Searching the papers now.', 'Still working on it.'],
};

/** What a call needs from the outside; all of it is replaced in tests. */
export interface CallDeps {
  createVad: VadFactory;
  transcribe: (wav: Blob) => Promise<{ text: string }>;
  speak: (text: string, lang: SpeakLang, signal: AbortSignal) => Promise<ArrayBuffer | null>;
  /** Sends a voice turn in the open chat; resolves when the turn is over. */
  sendTurn: (text: string, onEvent: (event: SSEEvent) => void) => Promise<void>;
  /** Cancels the running turn (the chat's Stop). */
  cancelTurn: () => void;
  /** True while the chat is running a turn (the call's own or another). */
  isBusy?: () => boolean;
  createQueue?: (events: AudioQueueEvents) => SpeechQueue;
  now?: () => number;
}

export interface SpeechQueue {
  enqueue(loader: AudioLoader): void;
  stop(): void;
  readonly busy: boolean;
}

export interface CallSnapshot {
  state: CallState;
  muted: boolean;
  transcript: string;
  error: string | null;
}

export class CallSession {
  private snapshot: CallSnapshot = { state: 'starting', muted: false, transcript: '', error: null };
  private readonly listeners = new Set<() => void>();
  private deps: CallDeps;
  private readonly queue: SpeechQueue;
  private readonly splitter = new SentenceSplitter();
  private readonly now: () => number;
  private vad: VadHandle | null = null;
  // Bumped by end(), so a start() still opening the microphone gives up.
  private startAttempt = 0;
  // Bumped per turn and on barge-in, so events from a cancelled turn are ignored.
  private turn = 0;
  private turnRunning = false;
  private lastHoldAt = -Infinity;
  private holdIndex = 0;
  private readonly holdAudio = new Map<string, Promise<ArrayBuffer | null>>();
  private lang: 'de' | 'en' | null = null;
  // Set when a read-aloud takes the speakers; the turn's remaining speech is dropped.
  private silenced = false;
  private readonly stopPlayback = () => {
    this.silenced = true;
    this.queue.stop();
    const { state } = this.snapshot;
    if (state === 'speaking' || state === 'thinking') this.update({ state: this.turnRunning ? 'thinking' : 'listening' });
  };

  constructor(deps: CallDeps) {
    this.deps = deps;
    this.now = deps.now ?? (() => Date.now());
    const events: AudioQueueEvents = {
      onPlayingChange: playing => {
        if (playing && this.snapshot.state === 'thinking') this.update({ state: 'speaking' });
      },
      onDrain: () => {
        if (this.snapshot.state !== 'speaking' && this.snapshot.state !== 'thinking') return;
        this.update({ state: this.turnRunning ? 'thinking' : 'listening' });
      },
    };
    this.queue = deps.createQueue ? deps.createQueue(events) : new AudioQueue(events);
  }

  get state(): CallSnapshot {
    return this.snapshot;
  }

  /** Swaps in the current send and cancel (the chat they act on can change). */
  setTurnHandlers(sendTurn: CallDeps['sendTurn'], cancelTurn: CallDeps['cancelTurn']): void {
    this.deps = { ...this.deps, sendTurn, cancelTurn };
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Opens the microphone. Also restarts a session that was ended. */
  async start(): Promise<void> {
    if (this.snapshot.state === 'ended') this.update({ state: 'starting', muted: false, error: null });
    claimPlayback(this.stopPlayback);
    const attempt = ++this.startAttempt;
    try {
      const vad = await this.deps.createVad({
        onSpeechStart: () => this.onSpeechStart(),
        onSpeechEnd: audio => void this.onSpeechEnd(audio),
      });
      if (attempt !== this.startAttempt) {
        void vad.destroy().catch(() => {});
        return;
      }
      this.vad = vad;
      await vad.start();
      // Ended while the microphone was opening: end() already destroyed it.
      if (attempt !== this.startAttempt) return;
      if (this.snapshot.state === 'starting') this.update({ state: 'listening' });
    } catch (e) {
      if (attempt !== this.startAttempt) return;
      const vad = this.vad;
      this.vad = null;
      void vad?.destroy().catch(() => {});
      const denied = e instanceof DOMException && e.name === 'NotAllowedError';
      this.update({
        state: 'error',
        error: denied
          ? 'Microphone access was denied. Allow it in the site settings to talk to Munin.'
          : 'The microphone could not be started.',
      });
    }
  }

  async setMuted(muted: boolean): Promise<void> {
    if (muted === this.snapshot.muted || this.snapshot.state === 'ended') return;
    this.update({ muted });
    try {
      if (muted) await this.vad?.pause();
      else await this.vad?.start();
    } catch {
      this.update({ error: 'The microphone could not be restarted.' });
    }
  }

  /** Hangs up: audio stops and the microphone is released. A running turn finishes in the chat. */
  end(): void {
    if (this.snapshot.state === 'ended') return;
    this.startAttempt++;
    this.turn++;
    this.queue.stop();
    releasePlayback(this.stopPlayback);
    this.update({ state: 'ended' });
    const vad = this.vad;
    this.vad = null;
    void vad?.destroy().catch(() => {});
  }

  private update(patch: Partial<CallSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...patch };
    for (const listener of this.listeners) listener();
  }

  private onSpeechStart(): void {
    if (this.snapshot.muted) return;
    const { state } = this.snapshot;
    if (state === 'thinking' || state === 'speaking') this.bargeIn();
  }

  private bargeIn(): void {
    this.turn++;
    this.queue.stop();
    this.splitter.reset();
    if (this.turnRunning) this.deps.cancelTurn();
    this.turnRunning = false;
    this.update({ state: 'listening' });
  }

  private async onSpeechEnd(audio: Float32Array): Promise<void> {
    if (this.snapshot.muted) return;
    const { state } = this.snapshot;
    if (state === 'ended' || state === 'error' || state === 'starting' || state === 'transcribing') return;
    if (state === 'thinking' || state === 'speaking') this.bargeIn();

    this.update({ state: 'transcribing', error: null });
    const turn = this.turn;
    let text: string;
    try {
      text = (await this.deps.transcribe(encodeWav(audio, 16000))).text.trim();
    } catch (e) {
      if (turn === this.turn && this.snapshot.state === 'transcribing') {
        this.update({ state: 'listening', error: e instanceof Error ? e.message : 'Transcription failed.' });
      }
      return;
    }
    if (turn !== this.turn || this.snapshot.state !== 'transcribing') return;
    if (!text) {
      this.update({ state: 'listening' });
      return;
    }
    this.lang = guessLang(text) ?? this.lang;
    this.update({ transcript: text });
    if (!(await this.waitUntilChatIdle())) {
      if (turn === this.turn && this.snapshot.state === 'transcribing') {
        this.update({ state: 'listening', error: BUSY_MESSAGE });
      }
      return;
    }
    if (turn !== this.turn || this.snapshot.state !== 'transcribing') return;
    void this.runTurn(text);
  }

  /** False if the chat is still running a turn after BUSY_WAIT_MS (a barge-in's cancel lands within it). */
  private async waitUntilChatIdle(): Promise<boolean> {
    const isBusy = this.deps.isBusy;
    if (!isBusy) return true;
    for (let waited = 0; isBusy(); waited += BUSY_POLL_MS) {
      if (waited >= BUSY_WAIT_MS) return false;
      await new Promise(resolve => setTimeout(resolve, BUSY_POLL_MS));
    }
    return true;
  }

  private async runTurn(text: string): Promise<void> {
    const turn = ++this.turn;
    this.turnRunning = true;
    this.silenced = false;
    this.splitter.reset();
    this.update({ state: 'thinking' });
    claimPlayback(this.stopPlayback);

    const onEvent = (event: SSEEvent) => {
      if (turn !== this.turn) return;
      switch (event.type) {
        case 'token':
          for (const sentence of this.splitter.push(event.data.content)) this.say(sentence);
          break;
        case 'tool_call':
          // The text so far is complete narration; say it before the tools run.
          for (const sentence of this.splitter.flush()) this.say(sentence);
          this.hold();
          break;
        // 'routing' starts every turn, quick answers included, so it does not
        // trigger a holding line; only a running tool does.
        case 'error':
          this.update({ error: event.data.message });
          break;
        default:
          break;
      }
    };

    try {
      await this.deps.sendTurn(text, onEvent);
    } catch (e) {
      if (turn === this.turn) this.update({ error: e instanceof Error ? e.message : 'The turn failed.' });
    }
    if (turn !== this.turn) return;
    this.turnRunning = false;
    for (const sentence of this.splitter.flush()) this.say(sentence);
    if (!this.queue.busy && (this.snapshot.state === 'thinking' || this.snapshot.state === 'speaking')) {
      this.update({ state: 'listening' });
    }
  }

  private say(sentence: string): void {
    if (this.silenced) return;
    const lang: SpeakLang = this.lang ?? 'auto';
    this.queue.enqueue(signal => this.deps.speak(sentence, lang, signal));
  }

  private hold(): void {
    if (this.silenced || this.queue.busy) return;
    const now = this.now();
    if (now - this.lastHoldAt < HOLD_INTERVAL_MS) return;
    this.lastHoldAt = now;
    const lang = this.lang ?? 'en';
    const lines = HOLDING_LINES[lang];
    const line = lines[this.holdIndex++ % lines.length];
    const key = `${lang}:${line}`;
    // Each line is fetched once per call and replayed from memory.
    this.queue.enqueue(async signal => {
      let audio = this.holdAudio.get(key);
      if (!audio) {
        audio = this.deps.speak(line, lang, signal).catch(() => null);
        this.holdAudio.set(key, audio);
      }
      const bytes = await audio;
      if (!bytes) this.holdAudio.delete(key);
      // Decoding detaches the buffer it is given, so hand out a copy.
      return bytes ? bytes.slice(0) : null;
    });
  }
}
