# Voice mode plan (Parakeet + Piper, CPU only)

Status: BUILDING (approved 2026-12-16 evening; overnight multi-agent build on
branch varghele/voice-mode, admin test 2026-12-17). Written 2026-12-16.

Decisions 2026-12-16: female voices, **kerstin-medium (de, CC0)** and
**cori-high (en-GB, public domain)**; scope phases 1-3, call mode and all voice
features admin-only behind a flag; phase 0 (own recordings) moves after the
admin test; every other open question takes its default.

## Goal

Talk to Munin hands-free, in German and English, the way a Claude voice
conversation works: speak, Munin answers out loud, interrupt it by speaking.
Every answer still comes from the normal chat turn (Qwen4 + tools + retrieval +
citations); voice only adds an ear and a mouth around it.

Hard constraints from the user:
- German and English.
- Runs on CPU. The GPUs stay with vLLM.

## Decisions taken before this plan

- **Pipeline, not a speech-to-speech model.** Open WebUI's "Standard" call
  mode is the model: speech to text, a normal chat turn, then text to speech
  sentence by sentence. A realtime speech model (Qwen3-Omni, MiniCPM-o) would
  need a GPU and would be a second, weaker brain that cannot use Munin's tools
  (see the 2026-12-16 discussion; Open WebUI's Realtime mode solves this by
  having the voice model delegate to the chat model, which only speeds up small
  talk).
- **Speech to text: Parakeet TDT 0.6B v3, int8 ONNX** (onnx-asr).
- **Text to speech: Piper** (German and English voices). Kokoro stays an option
  for English only if Piper's English voices are judged too flat.

## Benchmark (2026-12-16, hugin, Ryzen 9 9900X, 8 threads, CPU only)

Scripts and raw results: `backend/benchmarks/scripts/voice/`.

Speech to text, 30 German + 30 English FLEURS dev clips (read speech, about
10 to 12 s each), language auto-detected:

| Model | German WER | English WER | Time per clip, median / p90 |
|---|---|---|---|
| Parakeet TDT 0.6B v3, int8 | 4.5% | 6.5% | 0.17 s / 0.26 s |
| Whisper large-v3-turbo, int8 (faster-whisper) | 4.3% | 5.6% | 3.9 s / 4.2 s |

Text to speech, three answer-like sentences (about 19 s of audio):

| Voice | Lang | First sentence ready | Generation time / audio length |
|---|---|---|---|
| Piper thorsten-high | de | 0.31 s | 0.045 |
| Piper thorsten-medium | de | 0.12 s | 0.013 |
| Piper kerstin-low | de | 0.08 s | 0.010 |
| Piper lessac-high | en-US | 0.32 s | 0.046 |
| Piper alba-medium | en-GB | 0.09 s | 0.012 |
| Kokoro af_heart (fp32) | en-US | 0.48 s | 0.081 |
| Kokoro bm_george (fp32) | en-GB | 0.58 s | 0.081 |

Reading: speech in and out together add well under half a second per turn.
The wait a user feels is Munin's own turn (thinking plus tools), not the audio.
FLEURS is clean read speech; real microphones and mixed German/English jargon
will do worse, which phase 0 measures.

## Architecture

```
browser                                   hugin
-------                                   -----
mic -> Silero VAD (wasm) --speech end-->  POST /api/voice/transcribe  (retrieval, auth)
                                             -> munin-voice: Parakeet -> text
text -> normal chat turn (voice: true) -> POST /api/chat/completions (SSE, unchanged)
SSE tokens -> sentence splitter --------> POST /api/voice/speak  (retrieval, auth)
                                             -> speech cleanup -> munin-voice: Piper -> audio
audio queue -> speaker
speech during playback -> stop audio + POST /api/chat/completions/{id}/cancel
```

1. **munin-voice container** (new compose service on hugin, internal network
   only, no host port).
   - Small FastAPI app with two endpoints: `/transcribe` (16 kHz mono audio in,
     `{text, language, duration_ms}` out) and `/speak` (`{text, voice}` in,
     audio out, Opus or WAV).
   - Models are loaded once at start from `/opt/munin/data/models/voice/`,
     pinned to Hugging Face revisions and downloaded by a new
     `deploy.sh voice` step (same pattern as the backbone profiles).
   - CPU limit in compose (default `cpus: 4`, about 1.5 GB RAM), so a burst of
     voice traffic cannot starve retrieval or the sandbox.
   - A separate container keeps Piper (GPL-3.0) out of Munin's Apache-2.0 code
     and keeps onnxruntime/espeak out of the retrieval image.
2. **Retrieval proxies it.** `/api/voice/transcribe` and `/api/voice/speak` sit
   behind the normal user auth and the existing per-user throttle, so the
   browser never reaches munin-voice directly. That goes through the VPS
   (HTTPS, which browsers require for the microphone) and the tunnel like every
   other `/api` call.
3. **Speech cleanup lives server-side** in a pure, unit-tested function
   (`speech_text.py`) that `/speak` applies before Piper. It removes or rewrites:
   - citation markers `[1]`, DOIs and URLs;
   - markdown emphasis and headings;
   - code blocks and tables, replaced by one short line ("Den Code habe ich in
     den Chat geschrieben." / "The code is in the chat.");
   - LaTeX, which becomes a spoken form for simple cases and otherwise "see the
     chat";
   - units and symbols that espeak reads badly (mT, µ, ±, %, ranges), in both
     languages.
4. **Voice turn = normal chat turn with `voice: true`.** The backend then:
   - adds a short voice note to the system prompt: spoken answer, short
     paragraphs, no tables, offer details in the chat;
   - keeps the configured reasoning effort (was "lower it to medium"; Qwen4 has
     no medium, see As built);
   - records `via=voice` on the message and in usage_log.

   Transcripts are saved as ordinary user messages. Audio is never stored.
5. **Voice choice per reply** by language. The default is to detect the reply's
   language from the text (a stop-word ratio is enough for de vs en), with a
   user setting to force German or English.
6. **Waiting while tools run.** On `routing` / tool events the browser plays one
   short holding line ("Ich schaue in der Literatur nach..." / "Searching the
   papers..."), at most once per 8 s, from a fixed list rendered once at
   startup, so it costs nothing per turn.
7. **`answer_revised`.** The claim audit can change an answer after it was
   spoken. Default: speak nothing extra and let the chat show the revision. If
   the revision removed a claim, say one line ("Ich habe eine Angabe in der
   Antwort korrigiert, siehe Chat.").

## Phases

**Phase 0: own-voice check and voice choice (about half a day).**
- You record about 20 utterances: German, English, and mixed jargon ("die
  Batch-Size", "EPR-Spektrum bei 9,5 GHz"), at the desk and on the phone.
- Compare word error rate for Parakeet v3, the German Parakeet fine-tune
  (primeline) and Whisper turbo on them.
- You pick the German and English voices from the WAVs. If no German Piper
  voice is acceptable, Qwen3-TTS gets its own CPU benchmark before phase 2.
- Exit: speech-to-text model and voices chosen.

**Phase 1: munin-voice service + dictation button.**
- Container, `deploy.sh voice`, retrieval proxy, and a microphone button in
  `ChatInput` that records, transcribes and puts the text in the input box (no
  auto-send).
- Useful on its own and low risk; it proves the whole path (VPS, tunnel, auth,
  CPU limits) before anything plays audio.
- Tests: service unit tests with a short German and English WAV; proxy auth
  test; frontend test with a mocked recorder.

**Phase 2: read aloud.**
- A speaker button in `ReplyActions` reads a finished reply through the
  sentence splitter + `speech_text` + Piper.
- Tests: `speech_text` table-driven tests (citations, DOIs, code, tables,
  units, both languages); splitter tests (abbreviations like "z. B.", "et al.",
  decimals "9,5").

**Phase 3: call mode.**
- A call view with:
  - Silero VAD in the browser (`@ricky0123/vad-web`); speech end is about 1 s
    of silence, tunable;
  - auto-send as a voice turn, sentence-by-sentence playback while the answer
    streams, and barge-in that stops playback and cancels the turn through the
    existing cancel endpoint;
  - mute, end call, the waiting lines from item 6, and a screen wake lock.
- Backend: the `voice: true` turn shape (prompt note, effort, `via=voice`).
- Tests: a Playwright end-to-end test in Chromium that feeds a recorded WAV as
  the fake microphone
  (`--use-fake-device-for-media-stream --use-file-for-fake-audio-capture`) and
  checks that a voice turn is created and audio requests follow.

**Phase 3b: live words while speaking (added 2026-12-17 after the first admin
test).** The first build shows nothing until the speaker stops; Claude's voice
mode shows the words as they are heard. Parakeet is not a streaming model, but
it transcribes a 10 s clip in 0.1 to 0.3 s on CPU, so the browser re-sends the
audio so far and shows each result as a live, greyed-out line.
- Frontend (`src/lib/voice/`):
  - the recorder (dictation) and the VAD (call mode) keep the speech frames of
    the current utterance; while speech is active, a timer every 0.7 s sends a
    snapshot to `/api/voice/transcribe?partial=1`, at most one in flight, and
    skips a tick if nothing new arrived;
  - snapshots past 20 s send only the last 15 s, and the live line then
    starts with an ellipsis (the final pass still covers the whole clip);
  - dictation records in 500 ms slices and decodes the slices so far for each
    snapshot (checked in Chromium: 0.5 to 2.6 s of a live recording decode;
    Firefox and Safari untested, and a browser that cannot decode a partial
    recording just shows no live words);
  - the partial text shows greyed out under the mic (dictation) or in the call
    view, replaced on every update and cleared when the final transcript
    arrives; the final pass on the whole utterance is unchanged and is the only
    text ever sent or put in the input;
  - a late partial reply that arrives after the final one is dropped.
- Retrieval: `partial=1` passes through to the voice service; same admin gate
  and size cap; partial requests are not logged at INFO (one line per final).
- Voice service: `/transcribe?partial=1` never queues: if both transcription
  slots are busy it answers 429 at once, which the browser treats as "skip
  this tick". Final requests keep their queue. A separate counter in
  `/health` reports partial requests served and dropped.
- Open questions (defaults taken): both dictation and call mode; 0.7 s
  interval, only while voice activity is detected; admin only, like the rest
  of voice, until the CPU cost is measured.
- Checks: unit tests for the snapshot timer, the 20 s window, stale replies and
  the 429 skip; service tests for the never-queue rule; a load check of N
  simultaneous speakers (partials per second and CPU on the 4 voice cores).
- Built 2026-12-17 (branch `varghele/voice-live`): voice service 30 tests,
  retrieval voice routes 34, frontend 1428 (11 new for the transcriber, 4 for
  the call session, 1 for the call view), tsc and eslint clean. The load check
  is still to do once it runs on the real service.

**Phase 4: measure and polish.**
- Latency per turn, logged as end of speech -> transcript -> first token ->
  first audio, reported as p50/p90 on the admin page.
- A small userfail-style check that voice turns stay as good as typed ones
  (the same questions typed and spoken via the recorded clips, run-level
  comparison).
- Phone quirks: iOS Safari audio unlock on first tap, Bluetooth headsets.

## Capacity

- Per voice turn, the CPU cost is about 0.2 s of transcription plus about 0.02 s
  of Piper per second of spoken answer, on 4 threads at most.
- With `cpus: 4`, several simultaneous calls fit easily. If voice becomes heavy
  use, munin-voice is the first candidate to move to sleipnir.

## Licences

- Parakeet TDT 0.6B v3: CC-BY-4.0. Credit it in the docs and Credit page.
- Piper engine: GPL-3.0. That is acceptable as a separate service, never
  imported by Munin code.
- Piper voices: each has its own licence on its model card. Check the chosen
  ones before release; some datasets (for example lessac) carry research-only
  terms.
- Silero VAD: MIT.

## Open questions (defaults in brackets)

1. **Voices.** [thorsten-medium for German; English pending your listening.]
2. **Where voice activity detection runs.** [In the browser: no audio is sent
   until you speak.]
3. **Reasoning effort for voice turns.** [Medium; low if phase 4 shows waits
   over about 8 s with no quality loss.]
4. **Store audio.** [No, text transcripts only.]
5. **Who gets it.** [Admin-only feature flag first, then everyone.]
6. **Dictation button even without call mode.** [Yes, phase 1 ships it to
   everyone, since it is low risk.]
7. **Abliterated backbone.** Voice makes unsafe answers easier to trigger
   casually. [Voice inherits whatever safeguards the backbone has; nothing
   voice-specific.]

## Interfaces (fixed for the build; every component codes against these)

### munin-voice service (`backend/voice/`, compose service `voice`)

- FastAPI on port 8095, internal compose network only, no host port.
- Env: `VOICE_MODELS_DIR=/models`, `VOICE_THREADS=4`, `VOICE_MAX_AUDIO_S=120`.
- Models, read-only mount of `/opt/munin/data/models/voice`:
  - `/models/parakeet-tdt-0.6b-v3/`: `config.json`, `vocab.txt`, `nemo128.onnx`,
    `encoder-model.int8.onnx`, `decoder_joint-model.int8.onnx` from
    `istupakov/parakeet-tdt-0.6b-v3-onnx` @ `12905fe4f1766394867ef901b8ef4673a1f4fe2b`.
    Loaded with `onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path, quantization="int8")`.
  - `/models/piper/de_DE-kerstin-medium.onnx(.json)` and
    `/models/piper/en_GB-cori-high.onnx(.json)` from `rhasspy/piper-voices` @
    `614fc090ceb399b07c52e6c9e4c8cc6523a44b9f`.
- Pinned Python packages (versions measured on hugin): onnx-asr 0.13.0,
  onnxruntime 1.32.0, piper-tts 1.9.2, soundfile 0.14.0, numpy 2.x, fastapi,
  uvicorn.
- Endpoints:
  - `POST /transcribe`: raw request body is a WAV file (PCM16 or float32, any
    sample rate, mono or stereo, which is downmixed and resampled to 16 kHz).
    Returns `{"text": str, "duration_ms": int, "processing_ms": int}`. 400 for
    undecodable audio, 413 for audio over `VOICE_MAX_AUDIO_S`.
  - `POST /speak`: JSON `{"text": str (1..1000 chars), "lang": "de"|"en"}`.
    Returns `audio/wav`, PCM16 mono at the voice's own sample rate, with header
    `X-Voice: <voice name>`. 400 for empty or too-long text or an unknown lang.
    The text arrives already cleaned; the service does no cleanup.
  - `GET /health`: `{"ok": true, "stt": "parakeet-tdt-0.6b-v3-int8",
    "voices": {"de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"}}`.

### Retrieval (`backend/retrieval/`)

- Env: `VOICE_URL` (default `http://voice:8095`) and `VOICE_ENABLED`, one of
  `admin` (default), `all`, `off`.
- `GET /api/voice/status`: `{"enabled": bool, "call_mode": bool, "voices": {...}}`.
  `enabled` is true when the caller is allowed by `VOICE_ENABLED` and the
  service's `/health` answered (cached about 30 s). `call_mode` equals `enabled`
  for now.
- `POST /api/voice/transcribe`: raw WAV body (max 8 MB), allowed users only.
  Proxies to `/transcribe` and returns its JSON.
- `POST /api/voice/speak`: JSON `{"text": str, "lang": "auto"|"de"|"en"}`,
  allowed users only.
  - It runs `speech_text.clean(text, lang)`, resolves `auto` with
    `speech_text.detect_lang`, then proxies to `/speak`.
  - It returns the WAV with header `X-Munin-Voice-Lang`, or 204 when nothing
    speakable is left.
- `POST /api/chat/completions` accepts `"voice": true`. That turn gets:
  - the voice note in the system prompt: answer for listening, short, no
    tables or code (point to the chat instead), same language as the user;
  - reasoning effort: the configured one, optional `LLM_VOICE_REASONING_EFFORT`;
  - a `via=voice` marker on the stored user message, if the chat store has a
    metadata slot (skip the marker otherwise).

  Everything else about the turn is unchanged.

### Frontend (`frontend/webui/src/`)

- Everything voice-related shows only when `/api/voice/status` says
  `enabled`.
- Dictation: a mic button in `ChatInput`. It records with getUserMedia,
  encodes 16 kHz PCM16 WAV in the browser, posts to `/api/voice/transcribe`
  and inserts the text into the input box. It never auto-sends.
- Read aloud: a speaker button in `ReplyActions`. It splits the reply into
  sentences, fetches each with `/api/voice/speak` (`lang: "auto"`) one ahead
  of playback, and plays them in order. Clicking again stops it.
- Call mode: a call button next to the input opens a call view.
  - Turn-taking: voice activity detection in the browser (Silero via
    `@ricky0123/vad-web`, assets self-hosted, no CDN). Speech end sends the
    clip to transcribe, then the transcript goes out as a normal chat turn
    with `voice: true`.
  - Playback: the streamed answer goes through the sentence splitter, then
    speak, then an audio queue.
  - Barge-in: speech during playback stops audio and cancels the turn through
    the existing cancel endpoint.
  - Waiting: on tool/routing events, one spoken holding line at most every 8 s.
  - Controls: mute, end call, a screen wake lock while the call is open.

## As built (2026-12-17, overnight build, phases 1 to 3, admin only)

Commits `1f20824` (service), `e4b063b` (retrieval), `39e1367` (frontend),
merged to main as `42ec8cc`. Built by an 8-agent workflow (about 1.06M
tokens, 35 minutes): three builders, three reviewers, a fix pass, an
integration check.

**What exists**
- `backend/voice/`: munin-voice on port 8095 (Parakeet v3 int8 + Piper
  kerstin-medium / cori-high), compose profile `voice`, `deploy.sh voice`
  downloads the pinned models to `/opt/munin/data/models/voice`. Not part of
  `deploy.sh all`.
- Retrieval: `/api/voice/{status,transcribe,speak}` behind
  `VOICE_ENABLED=admin`, `speech_text.py` cleanup (citations, DOIs, URLs
  dropped; code and tables become "it's in the chat"), `voice: true` turns
  get a listening note and keep the configured effort (high on Qwen4).
- Frontend: dictation mic (never auto-sends, 2 minute limit), read-aloud per
  reply, call mode (browser Silero VAD, sentence-streamed speech, barge-in).
  The holding line plays only when a tool runs, not on every turn.

**Checks**
- Voice service tests 28 with stub models plus 1 with the real models.
- Retrieval hermetic tier 140/140 files; frontend 1356 tests, tsc and eslint
  clean (on merged main).
- Live check against a local container: transcription 0.2 to 0.3 s per
  clip; first sentence of speech about 0.1 s (kerstin) and 0.4 s (cori);
  about 1.1 GB memory; image 519 MB, cold start about 1.5 s.
- Ten review findings, all fixed (among them: mic left live when hanging up
  during the permission prompt, the 2 minute auto-stop losing the
  recording, call audio overlapping read-aloud, iOS silent switch).

**Known gaps**
- Not tested on real devices: iOS Safari, Firefox, Bluetooth headsets. Only
  headless Chromium.
- On loudspeakers, echo that the browser does not cancel can trigger
  barge-in. Headphones avoid it.
- Ending a call does not cancel a turn already running.
- No voice marker on stored messages: the chat store has no metadata
  column, so spoken turns look typed. Needs a schema change.
- `VOICE_MEM_LIMIT` 2G is tight for clips over a minute; use 3G if needed.
- URL removal can leave a stray connective word; a rare vad-web ONNX
  session leak.
- First admin test (2026-12-17): every voice turn failed with "The model
  request failed". The build sent reasoning effort `medium`, which Qwen4's
  template does not take (xhigh, high, low, off), so vLLM answered 400. Voice
  turns now keep the configured effort (high); `LLM_VOICE_REASONING_EFFORT`
  can set another value the backbone accepts.

**Deploy order** (from main, not during an eval): `deploy.sh voice`, then
`deploy.sh retrieval`, then the frontend rsync per `frontend/README.md`.
Phase 0 (own-voice recordings) and phase 4 (latency eval) are still open.

### Rollout

- 2026-12-17: opened to all users (`VOICE_ENABLED=all` in the cluster env),
  with the voice service at `VOICE_CPUS=8` and `VOICE_MEM_LIMIT=3G` (from 4
  cores and 2G), so both transcription slots run at full speed and long
  dictation fits. Backbone at the time: the abliterated Qwen4 profile, with
  the safeguards still being built (`SAFEGUARDS-PLAN.md`).
