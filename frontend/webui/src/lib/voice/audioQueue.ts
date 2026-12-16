/**
 * Plays spoken sentences in order. Each queued item is a loader that fetches
 * its audio; the next item is fetched while the current one plays (one ahead),
 * so speech runs on without gaps and without fetching a whole answer that may
 * be interrupted. stop() aborts the fetches and silences what is playing.
 *
 * All playback goes through one AudioContext. iOS only lets a page play sound
 * from a context resumed during a tap, so every voice control calls
 * unlockAudio() in its click handler.
 */

export type AudioLoader = (signal: AbortSignal) => Promise<ArrayBuffer | null>;

let sharedContext: AudioContext | null = null;

/** The page's playback context, made on first use; null where Web Audio is missing. */
export function getAudioContext(): AudioContext | null {
  if (sharedContext) return sharedContext;
  const Ctor = typeof window !== 'undefined'
    ? window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    : undefined;
  if (!Ctor) return null;
  try {
    sharedContext = new Ctor();
  } catch {
    return null;
  }
  return sharedContext;
}

/**
 * Safari 16.4+ (navigator.audioSession): 'playback' makes read-aloud audible
 * with the iPhone's silent switch on; 'auto' must be back before the
 * microphone opens, so the browser can pick a session that records.
 */
export function setAudioSessionType(type: 'playback' | 'auto'): void {
  try {
    const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession;
    if (session) session.type = type;
  } catch { /* not supported */ }
}

/** Call from a tap or click: resumes the context and plays a silent frame, which iOS needs. */
export function unlockAudio(): void {
  const ctx = getAudioContext();
  if (!ctx) return;
  try {
    if (ctx.state === 'suspended') void ctx.resume();
    const source = ctx.createBufferSource();
    source.buffer = ctx.createBuffer(1, 1, 22050);
    source.connect(ctx.destination);
    source.start(0);
  } catch { /* nothing to unlock */ }
}

// One voice at a time: starting a read-aloud or a call stops the other.
let currentOwner: (() => void) | null = null;

/** Stops whoever is playing now and makes `stop` the thing the next claim stops. */
export function claimPlayback(stop: () => void): void {
  const previous = currentOwner;
  currentOwner = stop;
  if (previous && previous !== stop) previous();
}

/** Gives up the claim, if `stop` still holds it. */
export function releasePlayback(stop: () => void): void {
  if (currentOwner === stop) currentOwner = null;
}

export function _resetAudioForTests(context: AudioContext | null = null): void {
  sharedContext = context;
  currentOwner = null;
}

interface Item {
  loader: AudioLoader;
  abort: AbortController;
  audio?: Promise<AudioBuffer | null>;
}

export interface AudioQueueEvents {
  /** Sound started (true) or the queue went quiet (false). */
  onPlayingChange?: (playing: boolean) => void;
  /** Everything queued has played (not called after stop()). */
  onDrain?: () => void;
  onError?: (error: unknown) => void;
}

export class AudioQueue {
  private items: Item[] = [];
  private running = false;
  private playing = false;
  private source: AudioBufferSourceNode | null = null;
  private endPlayback: (() => void) | null = null;
  // Bumped by stop(), so a loop that was waiting on a fetch knows to quit.
  private generation = 0;
  private readonly events: AudioQueueEvents;
  private readonly context: () => AudioContext | null;

  constructor(events: AudioQueueEvents = {}, context: () => AudioContext | null = getAudioContext) {
    this.events = events;
    this.context = context;
  }

  /** Something is playing or still waiting to. */
  get busy(): boolean {
    return this.running;
  }

  enqueue(loader: AudioLoader): void {
    this.items.push({ loader, abort: new AbortController() });
    this.prefetch();
    if (!this.running) void this.run();
  }

  stop(): void {
    this.generation++;
    for (const item of this.items) item.abort.abort();
    this.items = [];
    if (this.source) {
      try { this.source.stop(); } catch { /* already stopped */ }
      this.source = null;
    }
    this.endPlayback?.();
    this.endPlayback = null;
    this.running = false;
    this.setPlaying(false);
  }

  // Fetch the item that plays next and, while nothing plays, the one after it.
  private prefetch(): void {
    const ahead = this.playing ? 1 : 2;
    for (const item of this.items.slice(0, ahead)) {
      if (!item.audio) item.audio = this.load(item);
    }
  }

  private async load(item: Item): Promise<AudioBuffer | null> {
    try {
      const bytes = await item.loader(item.abort.signal);
      if (!bytes || item.abort.signal.aborted) return null;
      const ctx = this.context();
      if (!ctx) return null;
      return await ctx.decodeAudioData(bytes);
    } catch (e) {
      if (!item.abort.signal.aborted) this.events.onError?.(e);
      return null;
    }
  }

  private async run(): Promise<void> {
    const generation = this.generation;
    this.running = true;
    while (this.items.length > 0) {
      this.prefetch();
      const item = this.items[0];
      const audio = await item.audio;
      if (generation !== this.generation) return;
      this.items.shift();
      if (audio) await this.play(audio);
      if (generation !== this.generation) return;
    }
    this.running = false;
    this.setPlaying(false);
    this.events.onDrain?.();
  }

  private play(audio: AudioBuffer): Promise<void> {
    const ctx = this.context();
    if (!ctx) return Promise.resolve();
    return new Promise(resolve => {
      const source = ctx.createBufferSource();
      source.buffer = audio;
      source.connect(ctx.destination);
      this.source = source;
      this.endPlayback = resolve;
      source.onended = () => {
        if (this.source === source) this.source = null;
        resolve();
      };
      this.setPlaying(true);
      this.prefetch();
      source.start();
    });
  }

  private setPlaying(playing: boolean): void {
    if (this.playing === playing) return;
    this.playing = playing;
    this.events.onPlayingChange?.(playing);
  }
}
