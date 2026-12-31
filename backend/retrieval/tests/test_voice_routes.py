"""/api/voice/* (docs/agent-track/VOICE-MODE-PLAN.md, "Interfaces").

Who may use voice under VOICE_ENABLED (admin, all, off; admin fails closed),
the 8 MB upload cap, 204 when nothing speakable is left, and clean 502/503
errors when the voice service misbehaves or is down. The router is mounted on
a bare FastAPI app and the voice service is an httpx.MockTransport, so this
runs without main's dependencies or the network.

    python -m pytest backend/retrieval/tests/test_voice_routes.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import metrics_proxy  # noqa: E402
import voice_routes  # noqa: E402

ADMIN = {"X-Munin-User": "u1", "X-Munin-Email": "admin@example.org"}
USER = {"X-Munin-User": "u2", "X-Munin-Email": "user@example.org"}
HEALTH = {"ok": True, "stt": "parakeet-tdt-0.6b-v3-int8",
          "voices": {"de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"}}
WAV = b"RIFF" + b"\x00" * 64


class FakeVoice:
    """The munin-voice service: records calls, answers per path."""

    def __init__(self):
        self.calls: list[tuple[str, bytes]] = []
        self.queries: list[str] = []
        self.down = False
        self.status = {"/health": 200, "/transcribe": 200, "/speak": 200}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        self.calls.append((path, request.content))
        self.queries.append(request.url.query.decode() if isinstance(request.url.query, bytes)
                            else str(request.url.query))
        code = self.status[path]
        if code >= 400:
            return httpx.Response(code, json={"detail": "audio could not be decoded"})
        if path == "/health":
            return httpx.Response(200, json=HEALTH)
        if path == "/transcribe":
            return httpx.Response(200, json={"text": "hallo welt", "duration_ms": 900,
                                             "processing_ms": 120})
        return httpx.Response(200, content=b"RIFFwav", headers={
            "Content-Type": "audio/wav", "X-Voice": "en_GB-cori-high"})


@pytest.fixture
def svc(monkeypatch):
    fake = FakeVoice()
    monkeypatch.setattr(voice_routes, "_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(voice_routes, "_health_cache", (0.0, None))
    monkeypatch.setenv("VOICE_URL", "http://voice:8095")
    monkeypatch.setenv("VOICE_ENABLED", "admin")
    # The admin role lookup the other admin routes use, answered locally.
    monkeypatch.setattr(metrics_proxy, "is_configured", lambda: True)

    async def role(_client, email):
        return "admin" if email in ADMIN.values() else "user"
    monkeypatch.setattr(metrics_proxy, "lookup_role", role)
    return fake


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(voice_routes.router)
    return TestClient(app)


# -- who may use it ------------------------------------------------------------

def test_status_needs_a_signed_in_user(svc, client):
    assert client.get("/api/voice/status").status_code == 401


def test_admin_mode_status(svc, client):
    r = client.get("/api/voice/status", headers=ADMIN)
    assert r.json() == {"enabled": True, "call_mode": True, "voices": HEALTH["voices"]}
    assert client.get("/api/voice/status", headers=USER).json() == {
        "enabled": False, "call_mode": False, "voices": {}}


def test_admin_mode_blocks_non_admins(svc, client):
    assert client.post("/api/voice/transcribe", content=WAV, headers=USER).status_code == 403
    r = client.post("/api/voice/speak", json={"text": "Hi.", "lang": "en"}, headers=USER)
    assert r.status_code == 403
    assert not [c for c in svc.calls if c[0] != "/health"]


def test_admin_mode_fails_closed(svc, client, monkeypatch):
    monkeypatch.setattr(metrics_proxy, "is_configured", lambda: False)
    assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is False
    assert client.post("/api/voice/transcribe", content=WAV, headers=ADMIN).status_code == 403

    monkeypatch.setattr(metrics_proxy, "is_configured", lambda: True)

    async def broken(_client, email):
        raise httpx.ConnectError("auth down")
    monkeypatch.setattr(metrics_proxy, "lookup_role", broken)
    assert client.post("/api/voice/transcribe", content=WAV, headers=ADMIN).status_code == 403

    assert client.post("/api/voice/transcribe", content=WAV,
                       headers={"X-Munin-User": "u1"}).status_code == 403


def test_a_user_key_is_enough_for_the_admin_check(svc, client):
    """And with one the address is not asked: a host could give it to somebody else."""
    assert client.get("/api/voice/status", headers={"X-Munin-User": "u1"}).json()["enabled"] is True
    assert client.get("/api/voice/status", headers={**ADMIN, "X-Munin-User": "u2"}).json()["enabled"] is False


def test_all_mode_allows_everyone(svc, client, monkeypatch):
    monkeypatch.setenv("VOICE_ENABLED", "all")
    assert client.get("/api/voice/status", headers=USER).json()["enabled"] is True
    assert client.post("/api/voice/transcribe", content=WAV, headers=USER).status_code == 200


@pytest.mark.parametrize("mode", ["off", "bogus"])
def test_off_mode_allows_nobody(svc, client, monkeypatch, mode):
    monkeypatch.setenv("VOICE_ENABLED", mode)
    assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is False
    assert client.post("/api/voice/transcribe", content=WAV, headers=ADMIN).status_code == 403
    assert client.post("/api/voice/speak", json={"text": "Hi."}, headers=ADMIN).status_code == 403
    assert svc.calls == []


# -- status and the health cache ---------------------------------------------------

def test_status_is_false_when_the_service_is_down(svc, client):
    svc.down = True
    assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is False


def test_health_is_cached(svc, client):
    for _ in range(3):
        assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is True
    assert [c[0] for c in svc.calls] == ["/health"]


# -- transcribe ----------------------------------------------------------------

def test_transcribe_proxies_the_wav(svc, client):
    r = client.post("/api/voice/transcribe", content=WAV, headers=ADMIN)
    assert r.status_code == 200
    assert r.json() == {"text": "hallo welt", "duration_ms": 900, "processing_ms": 120}
    assert svc.calls == [("/transcribe", WAV)]


def test_transcribe_size_cap(svc, client):
    big = b"\x00" * (voice_routes.MAX_AUDIO_BYTES + 1)
    r = client.post("/api/voice/transcribe", content=big, headers=ADMIN)
    assert r.status_code == 413
    assert r.json()["detail"]["error"]["message"].startswith("Audio is larger than 8 MB")
    assert svc.calls == []


def test_transcribe_size_cap_without_content_length(svc, client):
    def chunks():
        for _ in range(9):
            yield b"\x00" * (1024 * 1024)
    r = client.post("/api/voice/transcribe", content=chunks(), headers=ADMIN)
    assert r.status_code == 413
    assert svc.calls == []


def test_transcribe_empty_body(svc, client):
    assert client.post("/api/voice/transcribe", content=b"", headers=ADMIN).status_code == 400


def test_transcribe_service_down_is_503(svc, client):
    svc.down = True
    r = client.post("/api/voice/transcribe", content=WAV, headers=ADMIN)
    assert r.status_code == 503
    assert r.json() == {"detail": {"error": {"message": "Voice service unavailable"}}}


def test_transcribe_service_error_is_502(svc, client):
    svc.status["/transcribe"] = 500
    assert client.post("/api/voice/transcribe", content=WAV, headers=ADMIN).status_code == 502


def test_transcribe_bad_audio_passes_the_400_through(svc, client):
    svc.status["/transcribe"] = 400
    r = client.post("/api/voice/transcribe", content=WAV, headers=ADMIN)
    assert r.status_code == 400
    assert r.json()["detail"]["error"]["message"] == "audio could not be decoded"


def test_transcribe_partial_passes_the_flag(svc, client):
    r = client.post("/api/voice/transcribe?partial=1", content=WAV, headers=ADMIN)
    assert r.status_code == 200
    assert svc.calls == [("/transcribe", WAV)]
    assert svc.queries == ["partial=1"]
    client.post("/api/voice/transcribe", content=WAV, headers=ADMIN)
    assert svc.queries[-1] == ""


def test_transcribe_partial_busy_passes_the_429_through(svc, client):
    svc.status["/transcribe"] = 429
    r = client.post("/api/voice/transcribe?partial=1", content=WAV, headers=ADMIN)
    assert r.status_code == 429


def test_transcribe_partial_needs_admin_too(svc, client):
    r = client.post("/api/voice/transcribe?partial=1", content=WAV, headers=USER)
    assert r.status_code == 403
    assert svc.calls == []


# -- speak ---------------------------------------------------------------------

def _speak_body(svc) -> dict:
    (path, content), = [c for c in svc.calls if c[0] == "/speak"]
    return json.loads(content)


def test_speak_cleans_and_proxies(svc, client):
    r = client.post("/api/voice/speak", headers=ADMIN,
                    json={"text": "The field was **340 mT** [1].", "lang": "en"})
    assert r.status_code == 200
    assert r.content == b"RIFFwav"
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["x-munin-voice-lang"] == "en"
    assert _speak_body(svc) == {"text": "The field was 340 millitesla.", "lang": "en"}


def test_speak_auto_detects_german(svc, client):
    r = client.post("/api/voice/speak", headers=ADMIN,
                    json={"text": "Die Probe ist bei 25 °C stabil.", "lang": "auto"})
    assert r.headers["x-munin-voice-lang"] == "de"
    assert _speak_body(svc) == {"text": "Die Probe ist bei 25 Grad Celsius stabil.", "lang": "de"}


def test_speak_lang_defaults_to_auto(svc, client):
    r = client.post("/api/voice/speak", headers=ADMIN, json={"text": "Is it stable?"})
    assert r.headers["x-munin-voice-lang"] == "en"


def test_speak_204_when_nothing_is_left(svc, client):
    r = client.post("/api/voice/speak", headers=ADMIN, json={"text": "[1] https://x.org", "lang": "en"})
    assert r.status_code == 204
    assert r.content == b""
    assert svc.calls == []


@pytest.mark.parametrize("body", [
    {"lang": "en"},
    {"text": 5},
    {"text": "Hi.", "lang": "fr"},
    {"text": "word " * 2000},
    {"text": "word " * 300, "lang": "en"},      # over 1000 chars after cleaning
    ["not", "an", "object"],
])
def test_speak_rejects_bad_bodies(svc, client, body):
    r = client.post("/api/voice/speak", headers=ADMIN, json=body)
    assert r.status_code == 400
    assert "error" in r.json()["detail"]
    assert [c for c in svc.calls if c[0] == "/speak"] == []


def test_speak_invalid_json(svc, client):
    r = client.post("/api/voice/speak", headers={**ADMIN, "Content-Type": "application/json"},
                    content=b"{nope")
    assert r.status_code == 400


def test_speak_service_down_is_503(svc, client):
    svc.down = True
    assert client.post("/api/voice/speak", headers=ADMIN, json={"text": "Hi."}).status_code == 503


def test_speak_service_error_is_502(svc, client):
    svc.status["/speak"] = 503
    assert client.post("/api/voice/speak", headers=ADMIN, json={"text": "Hi."}).status_code == 502


def test_a_failed_call_marks_the_service_down(svc, client):
    assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is True
    svc.down = True
    client.post("/api/voice/speak", headers=ADMIN, json={"text": "Hi."})
    svc.down = False
    assert client.get("/api/voice/status", headers=ADMIN).json()["enabled"] is False


def test_no_text_in_logs(svc, client, caplog):
    caplog.set_level("DEBUG", logger="voice_routes")
    client.post("/api/voice/speak", headers=ADMIN, json={"text": "Secret plans tonight."})
    client.post("/api/voice/transcribe", content=WAV, headers=ADMIN)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "Secret" not in logged and "hallo" not in logged
    assert "voice:" in logged


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
