/**
 * Whether the call view is open. The AudioContext the call listens on is made
 * in the tap that opens it (iOS only runs audio started from a tap) and closed
 * when the call closes.
 */

import { create } from 'zustand';
import { setAudioSessionType, unlockAudio } from '../lib/voice/audioQueue';

interface VoiceState {
  callOpen: boolean;
  /** Call from the tap that starts the call. */
  openCall: () => void;
  closeCall: () => void;
}

let callContext: AudioContext | null = null;

export const useVoiceStore = create<VoiceState>()(set => ({
  callOpen: false,
  openCall: () => {
    setAudioSessionType('auto');
    unlockAudio();
    if (!callContext && typeof AudioContext !== 'undefined') {
      try {
        callContext = new AudioContext();
      } catch {
        callContext = null;
      }
    }
    set({ callOpen: true });
  },
  closeCall: () => {
    const ctx = callContext;
    callContext = null;
    void ctx?.close().catch(() => {});
    set({ callOpen: false });
  },
}));

/** The open call's microphone AudioContext, or null (the detector then makes its own). */
export function getCallAudioContext(): AudioContext | null {
  return callContext;
}

export function _resetVoiceStoreForTests(): void {
  callContext = null;
  useVoiceStore.setState({ callOpen: false });
}
