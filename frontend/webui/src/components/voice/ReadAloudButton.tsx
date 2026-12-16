import { useEffect, useRef, useState } from 'react';
import { AudioQueue, claimPlayback, releasePlayback, setAudioSessionType, unlockAudio } from '../../lib/voice/audioQueue';
import { splitSentences } from '../../lib/voice/sentenceSplitter';
import { speak } from '../../lib/voice/voiceApi';
import { useUiStore } from '../../stores/uiStore';
import { SpeakerIcon, StopIcon } from './voiceIcons';

/**
 * Reads a reply out loud, sentence by sentence, fetching one sentence ahead.
 * Clicking again stops it; starting another reply (or a call) stops this one.
 */
export function ReadAloudButton({ content, className }: { content: string; className: string }) {
  const showToast = useUiStore(s => s.showToast);
  const [playing, setPlaying] = useState(false);
  const queue = useRef<AudioQueue | null>(null);
  const stopRef = useRef<(() => void) | null>(null);

  const stop = () => {
    queue.current?.stop();
    queue.current = null;
    if (stopRef.current) releasePlayback(stopRef.current);
    stopRef.current = null;
    setPlaying(false);
  };

  const start = () => {
    setAudioSessionType('playback');
    unlockAudio();
    let failed = false;
    const q = new AudioQueue({
      onDrain: stop,
      onError: () => {
        if (failed) return;
        failed = true;
        showToast('Part of the reply could not be read aloud.', 4000);
      },
    });
    queue.current = q;
    stopRef.current = () => {
      if (queue.current === q) stop();
      else q.stop();
    };
    claimPlayback(stopRef.current);
    setPlaying(true);
    for (const sentence of splitSentences(content)) {
      q.enqueue(signal => speak(sentence, 'auto', signal));
    }
    if (!q.busy) stop();
  };

  useEffect(() => () => {
    queue.current?.stop();
    if (stopRef.current) releasePlayback(stopRef.current);
  }, []);

  return (
    <button
      type="button"
      onClick={playing ? stop : start}
      className={className}
      aria-label={playing ? 'Stop reading aloud' : 'Read aloud'}
      aria-pressed={playing}
      title={playing ? 'Stop reading aloud' : 'Read aloud'}
    >
      {playing ? <StopIcon size={15} /> : <SpeakerIcon size={15} />}
    </button>
  );
}
