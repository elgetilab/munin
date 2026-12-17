"""munin-voice: speech to text (Parakeet TDT 0.6B v3) and text to speech (Piper).

Retrieval proxies /api/voice/* here; this service has no auth of its own and is
reachable only on the internal compose network. Models are loaded once at
start from VOICE_MODELS_DIR. See docs/agent-track/VOICE-MODE-PLAN.md.

Logs carry durations and sizes only, never transcripts or spoken text.
"""

from __future__ import annotations

import io
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import anyio
import numpy as np
import soundfile as sf
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

logger = logging.getLogger("munin-voice")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

STT_NAME = "parakeet-tdt-0.6b-v3-int8"
STT_ONNX_ASR_MODEL = "nemo-parakeet-tdt-0.6b-v3"
STT_DIR = "parakeet-tdt-0.6b-v3"
VOICE_FILES = {"de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"}

TARGET_RATE = 16000
MAX_TEXT_CHARS = 1000
# Concurrent inferences (STT and TTS together). Each one already uses
# VOICE_THREADS onnxruntime threads, so more would only queue inside the CPU quota.
MAX_CONCURRENT = 2
# Hard cap on the request body, before decoding: 120 s of 48 kHz float32 stereo
# is about 46 MB. Retrieval already caps its side at 8 MB.
MAX_BODY_BYTES = 64 * 1024 * 1024


@dataclass
class Voice:
    """A loaded TTS voice: synth(text) returns float32 mono samples in [-1, 1]."""

    name: str
    sample_rate: int
    synth: Callable[[str], np.ndarray]


class AudioError(ValueError):
    """The request body is not decodable audio."""


def decode_wav(data: bytes, max_seconds: float) -> tuple[np.ndarray, int, float]:
    """WAV bytes -> (float32 mono samples at the file's rate, rate, seconds).

    Raises AudioError for undecodable input and OverflowError when the audio is
    longer than max_seconds (checked from the header, before decoding samples).
    """
    try:
        with sf.SoundFile(io.BytesIO(data)) as f:
            rate, frames = f.samplerate, f.frames
            if rate <= 0:
                raise AudioError("bad sample rate")
            seconds = frames / rate
            if seconds > max_seconds:
                raise OverflowError(seconds)
            samples = f.read(dtype="float32", always_2d=True)
    except (RuntimeError, TypeError) as e:  # LibsndfileError is a RuntimeError
        raise AudioError(str(e)) from e
    if samples.shape[0] == 0:
        raise AudioError("no audio frames")
    return samples.mean(axis=1, dtype=np.float32), rate, seconds


def resample(samples: np.ndarray, rate: int, target: int = TARGET_RATE) -> np.ndarray:
    """Band-limited resampling through the spectrum (as scipy.signal.resample).

    Cutting the spectrum at the new Nyquist frequency is the anti-aliasing
    filter, so downsampling 48 kHz speech does not fold noise into the band.
    """
    if rate == target:
        return samples.astype(np.float32, copy=False)
    n_out = max(1, round(len(samples) * target / rate))
    spectrum = np.fft.rfft(samples)
    keep = n_out // 2 + 1
    if keep <= len(spectrum):
        spectrum = spectrum[:keep]
    else:
        spectrum = np.pad(spectrum, (0, keep - len(spectrum)))
    out = np.fft.irfft(spectrum, n=n_out) * (n_out / len(samples))
    return out.astype(np.float32)


def to_wav_pcm16(samples: np.ndarray, rate: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.clip(samples, -1.0, 1.0), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def create_app(stt: Callable[[np.ndarray], str], voices: dict[str, Voice],
               stt_name: str = STT_NAME, max_audio_s: float | None = None) -> FastAPI:
    """Build the app around already-loaded models.

    stt(samples) gets float32 mono samples at 16 kHz and returns the text.
    voices maps a language code ("de", "en") to its Voice. Tests pass fakes.
    """
    if max_audio_s is None:
        max_audio_s = float(os.environ.get("VOICE_MAX_AUDIO_S", "120"))
    app = FastAPI(title="munin-voice", docs_url=None, redoc_url=None, openapi_url=None)
    limiter = anyio.CapacityLimiter(MAX_CONCURRENT)
    # Live-words snapshots (phase 3b): served only when a slot is free, never
    # queued, so they cannot delay a final transcript or a spoken sentence.
    partials = {"served": 0, "dropped": 0}

    @app.get("/health")
    def health():
        return {"ok": True, "stt": stt_name,
                "voices": {lang: v.name for lang, v in voices.items()},
                "partials": dict(partials)}

    @app.post("/transcribe")
    async def transcribe(request: Request):
        partial = request.query_params.get("partial") in ("1", "true")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _error(413, "audio too large")
        try:
            samples, rate, seconds = decode_wav(body, max_audio_s)
        except OverflowError:
            return _error(413, f"audio longer than {max_audio_s:g} s")
        except AudioError:
            return _error(400, "undecodable audio (expected a WAV file)")

        def run() -> str:
            return stt(resample(samples, rate))

        t = time.perf_counter()
        if partial:
            try:
                limiter.acquire_nowait()
            except anyio.WouldBlock:
                partials["dropped"] += 1
                return _error(429, "busy, partial transcript skipped")
            try:
                # The slot is already held, so the worker thread must not wait on it.
                text = await anyio.to_thread.run_sync(run)
            finally:
                limiter.release()
            partials["served"] += 1
            took = time.perf_counter() - t
            logger.debug("transcribe partial audio=%.2fs took=%.3fs", seconds, took)
        else:
            text = await anyio.to_thread.run_sync(run, limiter=limiter)
            took = time.perf_counter() - t
            logger.info("transcribe audio=%.2fs rate=%d took=%.3fs", seconds, rate, took)
        return {"text": text, "duration_ms": _ms(seconds), "processing_ms": _ms(took),
                "partial": partial}

    @app.post("/speak")
    async def speak(request: Request):
        try:
            payload = await request.json()
        except ValueError:
            return _error(400, "body must be JSON")
        if not isinstance(payload, dict):
            return _error(400, "body must be a JSON object")
        text, lang = payload.get("text"), payload.get("lang")
        if not isinstance(lang, str) or lang not in voices:
            return _error(400, f"lang must be one of {sorted(voices)}")
        if not isinstance(text, str) or not text.strip():
            return _error(400, "text is empty")
        if len(text) > MAX_TEXT_CHARS:
            return _error(400, f"text longer than {MAX_TEXT_CHARS} characters")
        voice = voices[lang]

        def run() -> bytes:
            return to_wav_pcm16(voice.synth(text), voice.sample_rate)

        t = time.perf_counter()
        wav = await anyio.to_thread.run_sync(run, limiter=limiter)
        took = time.perf_counter() - t
        logger.info("speak lang=%s chars=%d bytes=%d took=%.3fs", lang, len(text), len(wav), took)
        return Response(wav, media_type="audio/wav", headers={"X-Voice": voice.name})

    return app


# ------------------------------------------------------------------------------
# Real models (imported lazily so the tests need neither onnx-asr nor piper)
# ------------------------------------------------------------------------------
def _session_options(threads: int):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    # The CPU arena keeps the high-water mark of every request: one 110 s clip
    # left the container at 4 GB resident until restart (measured 2026-12-16).
    # Without it, memory goes back to the OS after each request.
    so.enable_cpu_mem_arena = False
    return so


def load_stt(models_dir: Path, threads: int) -> Callable[[np.ndarray], str]:
    import onnx_asr

    model = onnx_asr.load_model(STT_ONNX_ASR_MODEL, models_dir / STT_DIR, quantization="int8",
                                sess_options=_session_options(threads))
    return lambda samples: model.recognize(samples, sample_rate=TARGET_RATE)


def load_voice(models_dir: Path, name: str, threads: int) -> Voice:
    import json

    import onnxruntime as ort
    from piper_tts import PiperConfig, PiperVoice

    onnx_path = models_dir / "piper" / f"{name}.onnx"
    with open(f"{onnx_path}.json", encoding="utf-8") as f:
        config = PiperConfig.from_dict(json.load(f))
    # Built directly rather than with PiperVoice.load, which gives onnxruntime
    # default options (one thread per core of the host, ignoring the CPU quota).
    piper = PiperVoice(
        session=ort.InferenceSession(str(onnx_path), sess_options=_session_options(threads),
                                     providers=["CPUExecutionProvider"]),
        config=config,
    )

    def synth(text: str) -> np.ndarray:
        chunks = [c.audio_float_array for c in piper.synthesize(text)]
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)

    return Voice(name=name, sample_rate=config.sample_rate, synth=synth)


def load_models(models_dir: Path, threads: int):
    stt = load_stt(models_dir, threads)
    voices = {lang: load_voice(models_dir, name, threads) for lang, name in VOICE_FILES.items()}
    return stt, voices


def create_app_from_env() -> FastAPI:
    """uvicorn entry point (--factory): load the models, then build the app."""
    models_dir = Path(os.environ.get("VOICE_MODELS_DIR", "/models"))
    threads = int(os.environ.get("VOICE_THREADS", "4"))
    t = time.perf_counter()
    stt, voices = load_models(models_dir, threads)
    # Warm both paths once so the first real request does not pay for it.
    stt(np.zeros(TARGET_RATE, np.float32))
    for v in voices.values():
        v.synth("Hallo." if v.name.startswith("de_") else "Hello.")
    logger.info("models loaded from %s in %.1fs (threads=%d)", models_dir,
                time.perf_counter() - t, threads)
    return create_app(stt, voices)
