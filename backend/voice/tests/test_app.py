"""The service with fake models: request handling, audio decoding and output."""

import io
import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import app as voice_app


class FakeSTT:
    """Records what it was given; answers with the number of samples."""

    def __init__(self):
        self.calls = []

    def __call__(self, samples):
        self.calls.append(samples)
        return f"heard {len(samples)} samples"


def fake_voice(name, rate):
    # Half a second of a quiet tone per call, whatever the text.
    t = np.arange(rate // 2) / rate
    return voice_app.Voice(name=name, sample_rate=rate,
                           synth=lambda text: (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32))


@pytest.fixture
def stt():
    return FakeSTT()


@pytest.fixture
def client(stt):
    voices = {"de": fake_voice("de_DE-kerstin-medium", 22050),
              "en": fake_voice("en_GB-cori-high", 22050)}
    return TestClient(voice_app.create_app(stt, voices, max_audio_s=5))


def wav(seconds, rate, channels=1, subtype="FLOAT"):
    n = int(seconds * rate)
    t = np.arange(n) / rate
    mono = 0.3 * np.sin(2 * np.pi * 300 * t)
    data = np.stack([mono, -mono * 0.5][:channels], axis=1) if channels > 1 else mono
    buf = io.BytesIO()
    sf.write(buf, data, rate, format="WAV", subtype=subtype)
    return buf.getvalue()


@pytest.mark.parametrize("subtype", ["FLOAT", "PCM_16"])
def test_transcribe_float32_and_pcm16_at_16k(client, stt, subtype):
    r = client.post("/transcribe", content=wav(1.0, 16000, subtype=subtype))
    assert r.status_code == 200
    body = r.json()
    assert body["text"] == "heard 16000 samples"
    assert body["duration_ms"] == 1000
    assert isinstance(body["processing_ms"], int)
    (samples,) = stt.calls
    assert samples.dtype == np.float32 and samples.ndim == 1
    assert 0.25 < np.abs(samples).max() <= 0.31


def test_stereo_is_downmixed(client, stt):
    r = client.post("/transcribe", content=wav(0.5, 16000, channels=2))
    assert r.status_code == 200
    (samples,) = stt.calls
    assert samples.ndim == 1 and len(samples) == 8000
    # Left 0.3 sin, right -0.15 sin: the mean is 0.075 sin.
    assert np.abs(samples).max() == pytest.approx(0.075, abs=0.005)


@pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000])
def test_resampled_to_16k(client, stt, rate):
    r = client.post("/transcribe", content=wav(2.0, rate, subtype="PCM_16"))
    assert r.status_code == 200
    assert r.json()["duration_ms"] == 2000
    (samples,) = stt.calls
    assert len(samples) == 32000
    # The tone survives resampling at about its original level.
    assert np.abs(samples[1000:-1000]).max() == pytest.approx(0.3, abs=0.02)


def test_resample_removes_content_above_new_nyquist():
    rate = 48000
    t = np.arange(rate) / rate
    tone = np.sin(2 * np.pi * 12000 * t).astype(np.float32)  # above 8 kHz
    out = voice_app.resample(tone, rate)
    assert len(out) == 16000
    assert np.abs(out).max() < 0.01


def test_too_long_audio_is_413(client, stt):
    r = client.post("/transcribe", content=wav(6.0, 8000, subtype="PCM_16"))
    assert r.status_code == 413
    assert stt.calls == []


@pytest.mark.parametrize("body", [b"", b"not audio at all", b"RIFF\x00\x00\x00\x00WAVEjunk"])
def test_garbage_is_400(client, stt, body):
    r = client.post("/transcribe", content=body)
    assert r.status_code == 400
    assert stt.calls == []


def test_empty_wav_is_400(client):
    assert client.post("/transcribe", content=wav(0, 16000)).status_code == 400


def test_speak_returns_pcm16_wav_with_voice_header(client):
    r = client.post("/speak", json={"text": "Hallo Welt.", "lang": "de"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["x-voice"] == "de_DE-kerstin-medium"
    assert r.content[:4] == b"RIFF" and r.content[8:12] == b"WAVE"
    info = sf.info(io.BytesIO(r.content))
    assert (info.format, info.subtype, info.channels, info.samplerate) == ("WAV", "PCM_16", 1, 22050)
    assert info.frames == 11025


def test_speak_english_voice(client):
    r = client.post("/speak", json={"text": "Hello.", "lang": "en"})
    assert r.status_code == 200 and r.headers["x-voice"] == "en_GB-cori-high"


@pytest.mark.parametrize("payload", [
    {"text": "", "lang": "de"},
    {"text": "   ", "lang": "en"},
    {"text": "x" * 1001, "lang": "en"},
    {"text": "Bonjour", "lang": "fr"},
    {"text": "Hallo", "lang": "auto"},
    {"text": "Hallo"},
    {"text": 5, "lang": "de"},
    {"text": "Hallo", "lang": ["de"]},
    {"text": "Hallo", "lang": {}},
    ["Hallo", "de"],
])
def test_speak_validation_is_400(client, payload):
    assert client.post("/speak", json=payload).status_code == 400


def test_speak_accepts_exactly_1000_chars(client):
    assert client.post("/speak", json={"text": "x" * 1000, "lang": "en"}).status_code == 200


def test_speak_non_json_is_400(client):
    r = client.post("/speak", content=b"text=hi", headers={"content-type": "text/plain"})
    assert r.status_code == 400


def test_health(client):
    assert client.get("/health").json() == {
        "ok": True, "stt": "parakeet-tdt-0.6b-v3-int8",
        "voices": {"de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"},
        "partials": {"served": 0, "dropped": 0}}


# ------------------------------------------------------------------------------
# Partial transcripts (phase 3b, live words): served when a slot is free,
# answered 429 at once when both are busy, never queued.
# ------------------------------------------------------------------------------
def test_partial_is_transcribed_and_flagged(client, stt):
    r = client.post("/transcribe?partial=1", content=wav(1.0, 16000))
    assert r.status_code == 200
    assert r.json()["text"] == "heard 16000 samples"
    assert r.json()["partial"] is True
    assert client.post("/transcribe", content=wav(1.0, 16000)).json()["partial"] is False
    assert client.get("/health").json()["partials"] == {"served": 1, "dropped": 0}


def test_partial_is_dropped_not_queued_when_busy():
    import threading
    import time as _time

    gate, entered = threading.Event(), threading.Semaphore(0)

    def blocking_stt(samples):
        entered.release()
        gate.wait(5)
        return "final"

    c = TestClient(voice_app.create_app(blocking_stt, {}, max_audio_s=5))
    with c:
        finals = [threading.Thread(target=c.post, args=("/transcribe",),
                                   kwargs={"content": wav(0.5, 16000)}) for _ in range(2)]
        for th in finals:
            th.start()
        assert entered.acquire(timeout=5) and entered.acquire(timeout=5)  # both slots held
        t = _time.monotonic()
        r = c.post("/transcribe?partial=1", content=wav(0.5, 16000))
        assert r.status_code == 429
        assert _time.monotonic() - t < 2  # answered at once, did not wait for a slot
        gate.set()
        for th in finals:
            th.join(5)
        assert c.post("/transcribe?partial=1", content=wav(0.5, 16000)).status_code == 200
        assert c.get("/health").json()["partials"] == {"served": 1, "dropped": 1}


# ------------------------------------------------------------------------------
# Real models: runs only when VOICE_MODELS_DIR points at the downloaded files.
# ------------------------------------------------------------------------------
MODELS_DIR = os.environ.get("VOICE_MODELS_DIR", "")
real_models = pytest.mark.skipif(
    not (MODELS_DIR and (Path(MODELS_DIR) / voice_app.STT_DIR / "encoder-model.int8.onnx").exists()),
    reason="VOICE_MODELS_DIR does not point at the voice models")


@real_models
def test_real_models_round_trip():
    stt, voices = voice_app.load_models(Path(MODELS_DIR), threads=4)
    client = TestClient(voice_app.create_app(stt, voices))
    assert client.get("/health").json()["voices"] == {
        "de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"}
    for lang, sentence, words in [
        ("de", "Das Spektrum wurde bei Raumtemperatur gemessen.", {"spektrum", "raumtemperatur"}),
        ("en", "The spectrum was measured at room temperature.", {"spectrum", "temperature"}),
    ]:
        spoken = client.post("/speak", json={"text": sentence, "lang": lang})
        assert spoken.status_code == 200
        assert sf.info(io.BytesIO(spoken.content)).duration > 1.0
        # Piper's own output fed back into Parakeet (at 22.05 kHz, so the
        # resampler is on the path too) must come back as the same words.
        heard = client.post("/transcribe", content=spoken.content)
        assert heard.status_code == 200
        text = heard.json()["text"].lower()
        assert all(w in text for w in words), text
