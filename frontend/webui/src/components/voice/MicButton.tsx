import { useEffect, useRef, useState } from 'react';
import { setAudioSessionType } from '../../lib/voice/audioQueue';
import { MIC_CONSTRAINTS, startRecording, type Recording } from '../../lib/voice/recorder';
import { transcribe } from '../../lib/voice/voiceApi';
import { useUiStore } from '../../stores/uiStore';
import { SpinnerIcon } from '../ui/icons';
import { MicIcon, StopIcon } from './voiceIcons';

/** The longest clip the service takes (VOICE_MAX_AUDIO_S). */
export const MAX_DICTATION_S = 120;
/** Dictation stops by itself here, short of the limit, so the clip still fits. */
export const AUTO_STOP_S = MAX_DICTATION_S - 2;

const BUTTON = 'p-2 rounded-lg transition-colors cursor-pointer disabled:cursor-not-allowed disabled:opacity-50';

function clock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/**
 * The composer's dictation button: tap to record, tap again to stop. The
 * recording is transcribed and handed to `onTranscript`, which puts it in the
 * input box; nothing is sent until the person sends it.
 */
export function MicButton({ onTranscript, disabled = false }: {
  onTranscript: (text: string) => void;
  disabled?: boolean;
}) {
  const showToast = useUiStore(s => s.showToast);
  const [phase, setPhase] = useState<'idle' | 'starting' | 'recording' | 'transcribing'>('idle');
  const [elapsed, setElapsed] = useState(0);
  const recording = useRef<Recording | null>(null);
  const startedAt = useRef(0);

  const finish = async () => {
    const rec = recording.current;
    if (!rec) return;
    recording.current = null;
    setPhase('transcribing');
    try {
      const { text } = await transcribe(await rec.stop(MAX_DICTATION_S));
      if (text.trim()) onTranscript(text.trim());
      else showToast('No speech was heard.', 4000);
    } catch (e) {
      showToast(e instanceof Error ? e.message : 'Transcription failed.', 6000);
    } finally {
      setPhase('idle');
    }
  };

  const begin = async () => {
    setAudioSessionType('auto');
    setPhase('starting');
    let stream: MediaStream;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('unsupported');
      stream = await navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS);
    } catch (e) {
      setPhase('idle');
      showToast(
        e instanceof DOMException && e.name === 'NotAllowedError'
          ? 'Microphone access was denied. Allow it in the site settings to dictate.'
          : 'The microphone could not be started.',
        6000,
      );
      return;
    }
    try {
      recording.current = startRecording(stream);
    } catch (e) {
      setPhase('idle');
      showToast(e instanceof Error ? e.message : 'Recording failed.', 6000);
      return;
    }
    startedAt.current = Date.now();
    setElapsed(0);
    setPhase('recording');
  };

  // The clock, and the stop at the time limit.
  useEffect(() => {
    if (phase !== 'recording') return;
    const id = setInterval(() => {
      const s = Math.floor((Date.now() - startedAt.current) / 1000);
      setElapsed(s);
      if (s >= AUTO_STOP_S) void finish();
    }, 250);
    return () => clearInterval(id);
  });

  // Leaving the page mid-recording releases the microphone.
  useEffect(() => () => recording.current?.cancel(), []);

  if (phase === 'recording') {
    return (
      <button
        type="button"
        onClick={() => void finish()}
        aria-label="Stop dictation"
        aria-pressed="true"
        title="Stop dictation"
        data-testid="composer-mic"
        className={`${BUTTON} flex items-center gap-1.5 text-error hover:bg-bg-tertiary`}
      >
        <span aria-hidden="true" className="w-2 h-2 rounded-full bg-error animate-pulse" />
        <span className="text-xs tabular-nums" data-testid="dictation-clock">{clock(elapsed)}</span>
        <StopIcon size={16} />
      </button>
    );
  }

  const busy = phase !== 'idle';
  return (
    <button
      type="button"
      onClick={() => void begin()}
      disabled={disabled || busy}
      aria-label={phase === 'transcribing' ? 'Transcribing' : 'Dictate'}
      aria-pressed="false"
      title={phase === 'transcribing' ? 'Transcribing' : 'Dictate'}
      data-testid="composer-mic"
      className={`${BUTTON} text-text-secondary enabled:hover:text-text-primary enabled:hover:bg-bg-tertiary`}
    >
      {busy ? <SpinnerIcon size={18} className="animate-spin" /> : <MicIcon size={18} />}
    </button>
  );
}
