/**
 * Whether voice is on for this user: /api/voice/status, asked once per page
 * load and shared by every voice control. Until it answers, and whenever it
 * says no, nothing voice-related renders.
 */

import { useEffect, useState } from 'react';
import { fetchVoiceStatus, VOICE_OFF, type VoiceStatus } from '../lib/voice/voiceApi';

let request: Promise<VoiceStatus> | null = null;
let known: VoiceStatus | null = null;

function loadVoiceStatus(): Promise<VoiceStatus> {
  request ??= fetchVoiceStatus().then(status => (known = status));
  return request;
}

export function useVoiceStatus(): VoiceStatus {
  const [status, setStatus] = useState<VoiceStatus>(known ?? VOICE_OFF);
  useEffect(() => {
    let live = true;
    void loadVoiceStatus().then(s => { if (live) setStatus(s); });
    return () => { live = false; };
  }, []);
  return status;
}

export function _resetVoiceStatusForTests(): void {
  request = null;
  known = null;
}
