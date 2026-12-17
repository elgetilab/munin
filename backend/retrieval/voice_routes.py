"""
HTTP surface for voice mode: speech to text and text to speech.

A self-contained APIRouter included by main.py. It proxies to the munin-voice
service (backend/voice/, Parakeet for STT and Piper for TTS, CPU only) on the
internal compose network, and adds what that service deliberately leaves out:
who may use it, the 8 MB upload cap, and making reply text speakable
(speech_text). Contract: docs/agent-track/VOICE-MODE-PLAN.md, "Interfaces".

Who may use it is VOICE_ENABLED:
    admin (default)  admins only, checked the way the other admin routes are
                     (auth's /admin/check-role via metrics_proxy); anything
                     that stops that check from answering means "no"
    all              every signed-in user
    off              nobody

Transcripts and reply text are never logged, only sizes and durations.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

import metrics_proxy
import speech_text
from user_key import request_user_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/voice", tags=["voice"])

MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_SPEAK_INPUT_CHARS = 8000     # raw reply text, before cleaning
MAX_SPEAK_CHARS = 1000           # the service's own limit, after cleaning
HEALTH_TTL_S = 30.0
TRANSCRIBE_TIMEOUT = httpx.Timeout(30.0, connect=3.0)
# A live-words snapshot is worthless once the next one is due, so it gets a
# short budget; the browser skips the tick on any error.
PARTIAL_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
SPEAK_TIMEOUT = httpx.Timeout(20.0, connect=3.0)
HEALTH_TIMEOUT = httpx.Timeout(3.0)

MODES = ("admin", "all", "off")

# Tests swap in an httpx.MockTransport.
_transport: Optional[httpx.AsyncBaseTransport] = None
# (expires_at_monotonic, health body or None when the service is down)
_health_cache: tuple[float, Optional[dict]] = (0.0, None)


def voice_url() -> str:
    return (os.getenv("VOICE_URL") or "http://voice:8095").rstrip("/")


def voice_mode() -> str:
    """VOICE_ENABLED, normalised. An unknown value means off (fail closed)."""
    mode = (os.getenv("VOICE_ENABLED") or "admin").strip().lower()
    if mode not in MODES:
        logger.warning("VOICE_ENABLED=%r is not one of %s; voice is off", mode, MODES)
        return "off"
    return mode


def _error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"message": message}})


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=_transport)


def _require_user(request: Request) -> str:
    """The caller's storage key (user_key.request_user_key), else 401."""
    key = request_user_key(request.headers)
    if not key:
        raise _error(401, "Missing authentication header")
    return key


async def _is_admin(request: Request) -> bool:
    """The admin check of main._require_admin_email, as a yes/no. A missing
    X-Munin-Email, an unconfigured role lookup or a failed lookup are all no."""
    if not metrics_proxy.is_configured():
        return False
    email = (request.headers.get("X-Munin-Email") or "").strip().lower()
    if not email:
        return False
    try:
        async with httpx.AsyncClient() as client:
            role = await metrics_proxy.lookup_role(client, email)
    except Exception as exc:
        logger.warning("voice: admin role lookup failed (%s)", type(exc).__name__)
        return False
    return role == "admin"


async def _allowed(request: Request) -> bool:
    """Whether this signed-in caller may use voice under VOICE_ENABLED."""
    _require_user(request)
    mode = voice_mode()
    if mode == "off":
        return False
    if mode == "all":
        return True
    return await _is_admin(request)


async def _require_allowed(request: Request) -> None:
    if not await _allowed(request):
        raise _error(403, "Voice mode is not enabled for this account")


def _mark_down() -> None:
    global _health_cache
    _health_cache = (time.monotonic() + HEALTH_TTL_S, None)


async def service_health() -> Optional[dict]:
    """The voice service's /health body, or None when it is down. Cached
    about 30 s either way, so the status poll does not hit the service."""
    global _health_cache
    expires_at, body = _health_cache
    if time.monotonic() < expires_at:
        return body
    body = None
    try:
        async with _client(HEALTH_TIMEOUT) as client:
            resp = await client.get(f"{voice_url()}/health")
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get("ok"):
                body = data
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("voice: health check failed (%s)", type(exc).__name__)
    _health_cache = (time.monotonic() + HEALTH_TTL_S, body)
    return body


def _upstream_message(resp: httpx.Response) -> str:
    """The service's own error text for a 4xx (it never contains user text)."""
    try:
        data = resp.json()
    except ValueError:
        data = None
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, dict):
        detail = (detail.get("error") or {}).get("message")
    if isinstance(detail, str) and detail:
        return detail
    return f"voice service returned {resp.status_code}"


async def _post(path: str, timeout: httpx.Timeout, **kwargs) -> httpx.Response:
    """POST to the voice service; maps transport failures and 5xx to 503/502
    and passes a 4xx through with the service's message."""
    try:
        async with _client(timeout) as client:
            resp = await client.post(f"{voice_url()}{path}", **kwargs)
    except httpx.TimeoutException:
        raise _error(503, "Voice service timed out")
    except httpx.HTTPError as exc:
        logger.warning("voice: %s failed (%s)", path, type(exc).__name__)
        _mark_down()
        raise _error(503, "Voice service unavailable")
    if resp.status_code >= 500:
        logger.warning("voice: %s returned %d", path, resp.status_code)
        raise _error(502, "Voice service error")
    if resp.status_code >= 400:
        raise _error(resp.status_code, _upstream_message(resp))
    return resp


async def _read_capped(request: Request, cap: int) -> bytes:
    """The raw request body, refusing anything over `cap` bytes before it is
    proxied (by Content-Length when sent, and while reading regardless)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > cap:
        raise _error(413, f"Audio is larger than {cap // (1024 * 1024)} MB")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            raise _error(413, f"Audio is larger than {cap // (1024 * 1024)} MB")
        chunks.append(chunk)
    return b"".join(chunks)


@router.get("/status")
async def status(request: Request) -> dict:
    if not await _allowed(request):
        return {"enabled": False, "call_mode": False, "voices": {}}
    health = await service_health()
    enabled = health is not None
    return {
        "enabled": enabled,
        "call_mode": enabled,
        "voices": (health or {}).get("voices") or {},
    }


@router.post("/transcribe")
async def transcribe(request: Request) -> dict:
    await _require_allowed(request)
    audio = await _read_capped(request, MAX_AUDIO_BYTES)
    if not audio:
        raise _error(400, "Empty audio")
    # partial=1: a live-words snapshot of the utterance so far (phase 3b). The
    # service answers 429 instead of queueing it when busy; that passes through.
    partial = request.query_params.get("partial") in ("1", "true")
    t0 = time.monotonic()
    resp = await _post("/transcribe?partial=1" if partial else "/transcribe",
                       PARTIAL_TIMEOUT if partial else TRANSCRIBE_TIMEOUT, content=audio,
                       headers={"Content-Type": "audio/wav"})
    try:
        data = resp.json()
    except ValueError:
        raise _error(502, "Voice service returned invalid JSON")
    if not isinstance(data, dict) or not isinstance(data.get("text"), str):
        raise _error(502, "Voice service returned an unexpected body")
    if not partial:
        logger.info("voice: transcribed %d bytes (%s ms audio) in %d ms",
                    len(audio), data.get("duration_ms"), int((time.monotonic() - t0) * 1000))
    return data


@router.post("/speak")
async def speak(request: Request) -> Response:
    await _require_allowed(request)
    try:
        body = await request.json()
    except Exception:
        raise _error(400, "Invalid JSON body")
    if not isinstance(body, dict):
        raise _error(400, "Request body must be an object")
    text = body.get("text")
    lang = body.get("lang", "auto")
    if not isinstance(text, str):
        raise _error(400, "text is required")
    if len(text) > MAX_SPEAK_INPUT_CHARS:
        raise _error(400, f"text is longer than {MAX_SPEAK_INPUT_CHARS} characters")
    if lang not in ("auto", "de", "en"):
        raise _error(400, "lang must be auto, de or en")
    if lang == "auto":
        lang = speech_text.detect_lang(text)
    spoken = speech_text.clean(text, lang)
    if not spoken:
        return Response(status_code=204, headers={"X-Munin-Voice-Lang": lang})
    if len(spoken) > MAX_SPEAK_CHARS:
        raise _error(400, f"text is longer than {MAX_SPEAK_CHARS} characters after cleaning; "
                          "send one sentence or paragraph at a time")
    t0 = time.monotonic()
    resp = await _post("/speak", SPEAK_TIMEOUT, json={"text": spoken, "lang": lang})
    logger.info("voice: spoke %d chars (%s) as %d bytes in %d ms",
                len(spoken), lang, len(resp.content), int((time.monotonic() - t0) * 1000))
    return Response(content=resp.content, media_type="audio/wav",
                    headers={"X-Munin-Voice-Lang": lang})
