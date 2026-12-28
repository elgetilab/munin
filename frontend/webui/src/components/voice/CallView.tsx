import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { RefObject } from 'react';
import { useEscape } from '../../hooks/useEscape';
import { useModal } from '../../hooks/useModal';
import type { SSEEvent } from '../../lib/types';
import { CallSession, type CallDeps, type CallState } from '../../lib/voice/callSession';
import { micVadFactory } from '../../lib/voice/vad';
import { speak, transcribe, transcribePartial } from '../../lib/voice/voiceApi';
import { useChatStore } from '../../stores/chatStore';
import { getCallAudioContext } from '../../stores/voiceStore';
import { CloseIcon } from '../ui/icons';
import { HangUpIcon, MicIcon, MicOffIcon } from './voiceIcons';

const LABEL: Record<CallState, string> = {
  starting: 'Starting the microphone',
  listening: 'Listening',
  transcribing: 'Transcribing',
  thinking: 'Thinking',
  speaking: 'Speaking',
  ended: 'Call ended',
  error: 'Microphone unavailable',
};

/** The chat takes no message: it runs a turn or an approved action (the
 *  composer's own busy test). */
function chatIsBusy(): boolean {
  const { streaming: { phase }, actionsPoll, decidingAction } = useChatStore.getState();
  return actionsPoll || decidingAction !== null || (phase !== 'idle' && phase !== 'done' && phase !== 'error');
}

// Tailwind's md breakpoint: below it the call covers the screen and is a dialog.
const BELOW_MD = '(width < 48rem)';

function subscribeBelowMd(onChange: () => void) {
  if (typeof window.matchMedia !== 'function') return () => {};
  const query = window.matchMedia(BELOW_MD);
  query.addEventListener('change', onChange);
  return () => query.removeEventListener('change', onChange);
}

function useBelowMd(): boolean {
  return useSyncExternalStore(subscribeBelowMd, () => typeof window.matchMedia === 'function' && window.matchMedia(BELOW_MD).matches);
}

/** Keeps the screen on while the call is open, taking the lock again when the tab comes back. */
function useWakeLock(): void {
  useEffect(() => {
    if (typeof navigator === 'undefined' || !('wakeLock' in navigator)) return;
    let lock: WakeLockSentinel | null = null;
    let closed = false;
    const acquire = async () => {
      if (document.visibilityState !== 'visible') return;
      try {
        const next = await navigator.wakeLock.request('screen');
        if (closed) void next.release();
        else lock = next;
      } catch { /* refused, e.g. low battery */ }
    };
    void acquire();
    document.addEventListener('visibilitychange', acquire);
    return () => {
      closed = true;
      document.removeEventListener('visibilitychange', acquire);
      void lock?.release().catch(() => {});
    };
  }, []);
}

/**
 * The call: talk, Munin answers out loud, speak over it to interrupt. A side
 * panel from md up, the whole screen on a phone. Turns go into the open chat
 * as ordinary messages.
 */
export function CallView({ sendTurn, cancelTurn, onClose, deps }: {
  /** Sends `text` as a voice turn in the open chat; resolves when it is over. */
  sendTurn: (text: string, onEvent: (event: SSEEvent) => void) => Promise<void>;
  cancelTurn: () => void;
  onClose: () => void;
  /** Tests replace the microphone, the detector and the endpoints. */
  deps?: Partial<CallDeps>;
}) {
  const [session] = useState(() => new CallSession({
    createVad: micVadFactory(getCallAudioContext()),
    transcribe: wav => transcribe(wav),
    transcribePartial: (wav, signal) => transcribePartial(wav, signal),
    speak: (text, lang, signal) => speak(text, lang, signal),
    sendTurn,
    cancelTurn,
    isBusy: chatIsBusy,
    ...deps,
  }));
  // The session outlives renders; keep it calling the current send and cancel
  // (they change with the chat, e.g. once a new chat has its id).
  useEffect(() => {
    session.setTurnHandlers(deps?.sendTurn ?? sendTurn, deps?.cancelTurn ?? cancelTurn);
  }, [session, sendTurn, cancelTurn, deps]);
  useWakeLock();

  // Focus goes to End call on open and back to what opened the call on close.
  // On a phone the call covers the chat, so it is a dialog there (focus kept
  // inside); as a side panel it is not, and Escape closes it either way.
  const belowMd = useBelowMd();
  const endRef = useRef<HTMLButtonElement>(null);
  const modal = useModal<HTMLElement>({ onClose, active: belowMd, initialFocusRef: endRef });
  useEscape(onClose, !belowMd);
  useEffect(() => {
    const opener = document.activeElement;
    endRef.current?.focus();
    return () => {
      // The call button is disabled while the call is open, so the browser may
      // have dropped focus to the page; then the call button gets it back.
      const back = opener instanceof HTMLElement && opener !== document.body && opener.isConnected
        ? opener
        : document.querySelector<HTMLElement>('[data-testid="composer-call"]');
      back?.focus();
    };
  }, []);

  // Open the microphone on mount, release everything on unmount. (StrictMode's
  // second mount starts the same session again after ending it.)
  useEffect(() => {
    void session.start();
    return () => session.end();
  }, [session]);

  return (
    <section
      {...modal.panelProps}
      aria-label="Voice call"
      data-testid="call-view"
      className="fixed inset-0 z-50 flex flex-col bg-bg-primary max-md:pt-[env(safe-area-inset-top)] max-md:pb-[env(safe-area-inset-bottom)] max-md:pl-[env(safe-area-inset-left)] max-md:pr-[env(safe-area-inset-right)] md:static md:z-auto md:w-80 md:shrink-0 md:border-l md:border-border"
    >
      <div className="flex items-center justify-between px-4 h-14 border-b border-border">
        <h2 id={modal.titleId} className="text-sm font-semibold text-text-primary">Voice call</h2>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close call"
          title="Close call"
          className="inline-flex items-center justify-center w-11 h-11 -mr-2 rounded-md text-text-secondary hover:text-text-primary hover:bg-bg-tertiary transition-colors cursor-pointer"
        >
          <CloseIcon size={14} />
        </button>
      </div>
      <CallBody session={session} onClose={onClose} endRef={endRef} />
    </section>
  );
}

function CallBody({ session, onClose, endRef }: {
  session: CallSession;
  onClose: () => void;
  endRef: RefObject<HTMLButtonElement | null>;
}) {
  const snap = useSyncExternalStore(l => session.subscribe(l), () => session.state);
  const { state, muted, transcript, partial, error } = snap;
  const active = state === 'listening' || state === 'speaking';
  const label = muted && state === 'listening' ? 'Muted' : LABEL[state];

  return (
    <div className="flex-1 flex flex-col items-center justify-between px-6 py-10 gap-8 min-h-0">
      <div className="flex-1 flex flex-col items-center justify-center gap-6 min-h-0 w-full">
        <div
          aria-hidden="true"
          className={`w-28 h-28 rounded-full flex items-center justify-center transition-colors ${
            state === 'speaking' ? 'bg-accent text-bg-primary'
            : state === 'error' ? 'bg-bg-tertiary text-error'
            : 'bg-bg-tertiary text-text-primary'
          } ${active && !muted ? 'animate-pulse' : ''}`}
        >
          {muted ? <MicOffIcon size={36} /> : <MicIcon size={36} />}
        </div>
        <p role="status" aria-live="polite" className="text-base font-medium text-text-primary" data-testid="call-state">
          {label}
        </p>
        {partial ? (
          // Live words while speaking (phase 3b): greyed, replaced as they change,
          // and not announced (the final transcript is what counts).
          <p className="text-sm text-text-tertiary italic text-center max-w-full break-words line-clamp-4"
            aria-hidden="true" data-testid="call-partial">
            {partial}
          </p>
        ) : transcript && (
          <p className="text-sm text-text-secondary text-center max-w-full break-words line-clamp-4">
            <span className="sr-only">You said: </span>{transcript}
          </p>
        )}
        {error && <p role="alert" className="text-sm text-error text-center">{error}</p>}
      </div>

      <div className="flex items-center gap-6">
        <button
          type="button"
          onClick={() => void session.setMuted(!muted)}
          disabled={state === 'error' || state === 'starting'}
          aria-pressed={muted}
          aria-label={muted ? 'Unmute' : 'Mute'}
          title={muted ? 'Unmute' : 'Mute'}
          className={`w-14 h-14 rounded-full flex items-center justify-center border border-border transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${
            muted ? 'bg-text-primary text-bg-primary' : 'bg-bg-secondary text-text-primary enabled:hover:bg-bg-tertiary'
          }`}
        >
          {muted ? <MicOffIcon size={22} /> : <MicIcon size={22} />}
        </button>
        <button
          ref={endRef}
          type="button"
          onClick={onClose}
          aria-label="End call"
          title="End call"
          className="w-14 h-14 rounded-full flex items-center justify-center bg-error text-white hover:opacity-90 transition-opacity cursor-pointer"
        >
          <HangUpIcon size={24} />
        </button>
      </div>
    </div>
  );
}
