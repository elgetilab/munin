/**
 * The browser side of the voice endpoints (retrieval proxies them to the
 * munin-voice service; see docs/agent-track/VOICE-MODE-PLAN.md, "Interfaces").
 *
 *   GET  /api/voice/status      who may use voice, and whether the service is up
 *   POST /api/voice/transcribe  WAV body in, { text, duration_ms, processing_ms } out
 *        ?partial=1               a live-words snapshot; 429 when the service is busy
 *   POST /api/voice/speak       { text, lang } in, WAV out, or 204 when nothing is speakable
 */

import { apiFetch } from '../api';
import { appUrl } from '../base';

export interface VoiceStatus {
  enabled: boolean;
  call_mode: boolean;
  voices?: Record<string, string>;
}

export interface Transcript {
  text: string;
  duration_ms: number;
  processing_ms: number;
}

export type SpeakLang = 'auto' | 'de' | 'en';

const API = appUrl('/api/voice');

export const VOICE_OFF: VoiceStatus = { enabled: false, call_mode: false };

/** Never rejects: anything but a clear yes means voice stays hidden. */
export async function fetchVoiceStatus(): Promise<VoiceStatus> {
  try {
    const res = await apiFetch(`${API}/status`);
    if (!res.ok) return VOICE_OFF;
    const body = await res.json() as Partial<VoiceStatus>;
    const enabled = body.enabled === true;
    return { enabled, call_mode: enabled && body.call_mode === true, voices: body.voices };
  } catch {
    return VOICE_OFF;
  }
}

/** Sends a WAV recording and returns what was said. Throws with a message a person can read. */
export async function transcribe(wav: Blob, signal?: AbortSignal): Promise<Transcript> {
  const res = await apiFetch(`${API}/transcribe`, {
    method: 'POST',
    headers: { 'Content-Type': 'audio/wav' },
    body: wav,
    signal,
  });
  if (res.status === 413) throw new Error('That recording is too long. Two minutes at most.');
  if (!res.ok) throw new Error(res.status === 400 ? 'The recording could not be read.' : 'Transcription failed. Please try again.');
  return res.json();
}

/**
 * A live-words snapshot (phase 3b): the text so far, or null when the service
 * skipped it (busy, 429) or anything else went wrong. Never shown as an error.
 */
export async function transcribePartial(wav: Blob, signal?: AbortSignal): Promise<string | null> {
  const res = await apiFetch(`${API}/transcribe?partial=1`, {
    method: 'POST',
    headers: { 'Content-Type': 'audio/wav' },
    body: wav,
    signal,
  });
  if (!res.ok) return null;
  const body = await res.json() as Partial<Transcript>;
  return typeof body.text === 'string' ? body.text : null;
}

/** The spoken form of `text` as WAV bytes, or null when nothing in it can be spoken (204). */
export async function speak(text: string, lang: SpeakLang = 'auto', signal?: AbortSignal): Promise<ArrayBuffer | null> {
  const res = await apiFetch(`${API}/speak`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, lang }),
    signal,
  });
  if (res.status === 204) return null;
  if (!res.ok) throw new Error('Speech failed.');
  return res.arrayBuffer();
}
