"""Forwarding helper for /api/jobs/* and /api/admin/jobs* (Munin jobs, J2).

The job broker (backend/jobs, a host service) listens only on a unix socket;
retrieval mounts the socket's directory and forwards the public routes to it
with the `/api` prefix removed. Contract: docs/MUNIN-JOBS-INTERFACES.md,
sections 1.3, 4 and 5. Bodies and status codes pass through unchanged; this
module adds who may use jobs (JOBS_ENABLED), the identity headers, the
timeouts and the 503 when the broker is not reachable.

Retrieval never copies client headers to the broker. It sets X-Munin-User and
X-Munin-Email (user routes) or X-Munin-Admin-Email (admin routes, after the
admin check), plus Content-Type and Content-Length.

Path parameters are checked here before they go into a broker URL: httpx
normalises dot segments, so an unchecked "../" in a file path could reach a
different broker route, and the broker trusts the socket. Job ids, file paths,
user keys and pool users each have a fixed shape (contract sections 0, 4.6).

File contents, log text and args are never logged.

Who may use jobs is JOBS_ENABLED (read like VOICE_ENABLED):
    admin (default)  admins only, through auth's role lookup (metrics_proxy);
                     any failure of that lookup means no
    all              every signed-in user
    off              nobody
"""

from __future__ import annotations

import logging
import os
import re
from typing import Optional
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse

import metrics_proxy
from user_key import USER_KEY, request_user_key, role_subject

logger = logging.getLogger(__name__)

DEFAULT_SOCKET = "/run/munin-jobs/broker.sock"
BROKER_BASE = "http://broker"
MODES = ("admin", "all", "off")

JSON_TIMEOUT = httpx.Timeout(15.0, connect=2.0)
LOG_TIMEOUT = httpx.Timeout(10.0, connect=2.0)
UPLOAD_TIMEOUT = httpx.Timeout(connect=2.0, read=120.0, write=60.0, pool=2.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(connect=2.0, read=60.0, write=15.0, pool=2.0)

# JSON request bodies are small (a job's settings); uploads go through
# forward_upload, which streams.
MAX_JSON_BODY = 1024 * 1024

DOWNLOAD_HEADERS = ("content-type", "content-length", "content-disposition",
                    "x-content-type-options", "content-security-policy")

JOB_ID_RE = re.compile(r"^j[0-9a-f]{12}$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._ -]{0,127}$")
AREAS = ("in", "work", "out")
MAX_PATH_SEGMENTS = 8          # after the area, as the contract counts them
MAX_PATH_CHARS = 512
MAX_READ_SEGMENTS = 64         # downloads: names a job wrote (munin_jobs.paths)
MAX_READ_CHARS = 4096
# u<id> and h-<id> keys, plus the address form callers from before user keys still send.
USER_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+-]{0,253}$")
POOL_USER_RE = re.compile(r"^munin-job-[0-9]{3}$")

UNAVAILABLE = "The job service is not reachable right now."

# Tests swap in an httpx.MockTransport (or their own transport).
_transport: Optional[httpx.AsyncBaseTransport] = None


def socket_path() -> str:
    return (os.getenv("MUNIN_JOBS_SOCKET") or DEFAULT_SOCKET).strip()


def jobs_mode() -> str:
    """JOBS_ENABLED, normalised. An unknown value means off (fail closed)."""
    mode = (os.getenv("JOBS_ENABLED") or "admin").strip().lower()
    if mode not in MODES:
        logger.warning("JOBS_ENABLED=%r is not one of %s; jobs are off", mode, MODES)
        return "off"
    return mode


def error(status: int, code: str, message: str, **extra) -> HTTPException:
    """An error retrieval raises itself; on the wire it is
    {"detail": {"error": {"code", "message", ...}}} (contract 4.1)."""
    return HTTPException(status_code=status,
                         detail={"error": {"code": code, "message": message, **extra}})


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    transport = _transport or httpx.AsyncHTTPTransport(uds=socket_path())
    return httpx.AsyncClient(transport=transport, base_url=BROKER_BASE, timeout=timeout)


# ── Who is calling ──────────────────────────────────────────────────────────

def require_user(request: Request) -> str:
    key = request_user_key(request.headers)
    if not key:
        raise error(401, "unauthorized", "You need to be signed in.")
    return key


async def is_admin(request: Request) -> bool:
    """main._require_admin_email as a yes/no: no user in the headers, an
    unconfigured role lookup or a failed lookup are all no."""
    if not metrics_proxy.is_configured():
        return False
    subject = role_subject(request.headers)
    if not subject:
        return False
    try:
        async with httpx.AsyncClient() as client:
            role = await metrics_proxy.lookup_role(client, subject)
    except Exception as exc:
        logger.warning("jobs: admin role lookup failed (%s)", type(exc).__name__)
        return False
    return role == "admin"


async def require_jobs_user(request: Request) -> str:
    """The caller's user key when JOBS_ENABLED lets them use jobs, else
    401 (not signed in) or 403 jobs_disabled."""
    key = require_user(request)
    mode = jobs_mode()
    allowed = mode == "all" or (mode == "admin" and await is_admin(request))
    if not allowed:
        raise error(403, "jobs_disabled", "Jobs are not enabled for this account.")
    return key


def user_headers(request: Request, key: str) -> dict[str, str]:
    # For a user without an address the gateway sends the key there. The broker
    # would take that for a mailbox.
    email = (request.headers.get("X-Munin-Email") or "").strip()
    return {"X-Munin-User": key, "X-Munin-Email": email if "@" in email else ""}


def admin_headers(request: Request) -> dict[str, str]:
    # main._require_admin_email already checked that the caller is an admin. This
    # is only the record of who did it; an admin from a host may have no address.
    who = (request.headers.get("X-Munin-Email") or "").strip().lower() or request_user_key(request.headers)
    return {"X-Munin-Admin-Email": who or ""}


# ── Path parameters ─────────────────────────────────────────────────────────

def job_id(value: str) -> str:
    """A job id as the broker path segment. Anything else cannot be a job:
    404 job_not_found, the same answer as another user's job."""
    if not JOB_ID_RE.match(value or ""):
        raise error(404, "job_not_found", "There is no such job.")
    return value


def _read_segment_ok(s: str) -> bool:
    if not s or s in (".", "..") or "\x00" in s:
        return False
    try:
        return len(s.encode("utf-8")) <= 255
    except UnicodeEncodeError:
        return False


def file_path(value: str, *, area: Optional[str] = None, read: bool = False) -> str:
    """A wire file path (`in/data/a.csv`), URL-quoted segment by segment.
    `area` set: the path is relative to that area (the upload routes).
    `read`: a download, where any name a job wrote is fine except "." and
    ".." and NUL (the broker opens it without following anything)."""
    full = f"{area}/{value}" if area else (value or "")
    segments = full.split("/")
    if read:
        ok = (len(full) <= MAX_READ_CHARS and len(segments) >= 2 and segments[0] in AREAS
              and len(segments) - 1 <= MAX_READ_SEGMENTS and all(_read_segment_ok(s) for s in segments[1:]))
    else:
        ok = (
            len(full) <= MAX_PATH_CHARS
            and len(segments) >= 2
            and segments[0] in AREAS
            and len(segments) - 1 <= MAX_PATH_SEGMENTS
            and all(SEGMENT_RE.match(s) for s in segments[1:])
        )
    if not ok:
        raise error(400, "invalid_path", "That file path is not allowed.")
    return "/".join(quote(s, safe="") for s in segments)


def user_key_param(value: str) -> str:
    # A host's id may contain "..", which its "h-" keeps from being a dot segment.
    if not USER_KEY_RE.match(value or "") or (".." in value and not USER_KEY.fullmatch(value)):
        raise error(400, "invalid_request", "That is not a user key.", field="user_key")
    return quote(value, safe="@")


def pool_user(value: str) -> str:
    if not POOL_USER_RE.match(value or ""):
        raise error(400, "invalid_request", "That is not a pool account.", field="pool_user")
    return value


def _url(path: str, request: Request) -> str:
    # From the scope: request.url re-parses the decoded path, so a "%3F" in
    # a path parameter would show up as a query string there.
    query = request.scope.get("query_string", b"").decode("latin-1")
    return f"{path}?{query}" if query else path


# ── Forwarding ──────────────────────────────────────────────────────────────

def _relay(resp: httpx.Response) -> Response:
    """The broker's answer unchanged: status and body (JSON), 204 empty."""
    if resp.status_code == 204:
        return Response(status_code=204)
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"))


def _unreachable(path_kind: str, exc: Exception) -> HTTPException:
    logger.warning("jobs: broker %s failed (%s)", path_kind, type(exc).__name__)
    return error(503, "jobs_unavailable", UNAVAILABLE)


async def _json_body(request: Request) -> tuple[Optional[bytes], dict[str, str]]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_JSON_BODY:
        raise error(400, "invalid_request", "The request body is too large.", field="body")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_JSON_BODY:
            raise error(400, "invalid_request", "The request body is too large.", field="body")
        chunks.append(chunk)
    body = b"".join(chunks)
    headers: dict[str, str] = {}
    if body:
        headers["Content-Type"] = request.headers.get("content-type") or "application/json"
    return (body or None), headers


async def forward_json(request: Request, method: str, path: str, headers: dict[str, str],
                       *, timeout: httpx.Timeout = JSON_TIMEOUT, kind: str = "call") -> Response:
    """A JSON route: small body read here, broker answer relayed as is."""
    body, extra = await _json_body(request) if method in ("POST", "PUT", "PATCH") else (None, {})
    try:
        async with _client(timeout) as client:
            resp = await client.request(method, _url(path, request), content=body,
                                        headers={**headers, **extra})
    except httpx.HTTPError as exc:
        raise _unreachable(kind, exc)
    if resp.status_code >= 500:
        logger.warning("jobs: broker %s answered %d", kind, resp.status_code)
    return _relay(resp)


async def forward_upload(request: Request, path: str, headers: dict[str, str]) -> Response:
    """PUT a file chunk: the request body goes to the broker as it arrives,
    never read into memory here (the broker counts and caps it)."""
    out = dict(headers)
    out["Content-Type"] = request.headers.get("content-type") or "application/octet-stream"
    length = request.headers.get("content-length")
    if length and length.isdigit():
        out["Content-Length"] = length
    try:
        async with _client(UPLOAD_TIMEOUT) as client:
            resp = await client.request("PUT", _url(path, request), content=request.stream(),
                                        headers=out)
    except httpx.HTTPError as exc:
        raise _unreachable("upload", exc)
    if resp.status_code >= 500:
        logger.warning("jobs: broker upload answered %d", resp.status_code)
    return _relay(resp)


async def forward_download(request: Request, path: str, headers: dict[str, str]) -> Response:
    """GET a file or a zip: the broker's body streamed to the client chunk by
    chunk, with the headers that describe it. Errors (JSON) are relayed whole."""
    client = _client(DOWNLOAD_TIMEOUT)
    try:
        upstream = await client.send(client.build_request("GET", _url(path, request),
                                                          headers=headers), stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise _unreachable("download", exc)
    if upstream.status_code >= 400:
        try:
            await upstream.aread()
        except httpx.HTTPError as exc:
            raise _unreachable("download", exc)
        finally:
            await upstream.aclose()
            await client.aclose()
        return _relay(upstream)

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        except httpx.HTTPError as exc:
            # Headers are already sent; the client sees a cut body.
            logger.warning("jobs: download stream broke (%s)", type(exc).__name__)
        finally:
            await upstream.aclose()
            await client.aclose()

    out = {k: v for k, v in upstream.headers.items() if k.lower() in DOWNLOAD_HEADERS}
    return StreamingResponse(body(), status_code=upstream.status_code, headers=out)
