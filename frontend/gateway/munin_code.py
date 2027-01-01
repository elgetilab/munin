"""Munin Code: connect codes, the public settings file and the build mirror.

Munin Code is upstream Qwen Code, unmodified, configured to use this API.
See docs/agent-track/MUNIN-CODE-PLAN.md.

  POST /api/munin-code/connect       browser session -> one-time install code
  POST /munin-code/redeem            public (api host), code -> named API key
  GET  /munin-code/latest.json       public, the promoted build on our mirror
  GET  /munin-code/settings.json     public, settings.json without a key
  GET  /munin-code/files/<v>/<name>  public, the mirrored upstream archives

The mirror task asks the cluster which upstream version passed the gate
(GET /api/munin-code/approved), copies that release from GitHub, checks each
file against the cluster's sha256, and only then points latest.json at it.

Routes are registered by register(app, gw), where gw is the main module.
Helpers are looked up on gw at call time, so tests can monkeypatch main.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

import user_blocks
from product import PRODUCT

log = logging.getLogger("api-gateway.munin-code")

_gw = None  # the main module, set by register()

MIRROR_DIR = Path(os.environ.get("MUNIN_CODE_DIR", "/mnt/uploads/munin-code"))
RELEASE_BASE = os.environ.get(
    "MUNIN_CODE_RELEASE_BASE", "https://github.com/QwenLM/qwen-code/releases/download").rstrip("/")
MIRROR_INTERVAL_S = float(os.environ.get("MUNIN_CODE_MIRROR_INTERVAL_S") or 3600)
MAX_ASSET_BYTES = 512 * 1024 * 1024
KEEP_VERSIONS = 2

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_TTL = timedelta(minutes=15)
MAX_OPEN_CODES = 5
REDEEM_LIMIT = 10
REDEEM_WINDOW_S = 600.0

# The three builds we mirror, by platform, with upstream's file names.
ASSETS = {
    "linux-x64": "qwen-code-linux-x64.tar.gz",
    "linux-arm64": "qwen-code-linux-arm64.tar.gz",
    "win-x64": "qwen-code-win-x64.zip",
}
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

DEFAULT_CONTEXT_WINDOW = 131072
RAVEN_PATH = Path(__file__).resolve().parent / "munin_code_raven.txt"

_redeem_hits: dict[str, deque] = {}
_mirror_lock = asyncio.Lock()


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def domain(request: Request | None = None) -> str:
    """MUNIN_DOMAIN, or the request host without its first label."""
    d = (os.environ.get("MUNIN_DOMAIN") or "").strip()
    if d:
        return d
    host = (request.headers.get("host") if request else "") or "localhost"
    host = host.split(":")[0]
    parts = host.split(".")
    if len(parts) > 2 and parts[0] in ("chat", "api", "docs", "search", "upload", "auth"):
        return ".".join(parts[1:])
    return host


# ── Schema ──────────────────────────────────────────────────────────────────

def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS munin_code_codes (
            code_hash TEXT PRIMARY KEY,
            user_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            key_id TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_mc_codes_user ON munin_code_codes(user_key, expires_at);
    """)


def normalize_code(code: str) -> str:
    return re.sub(r"[\s-]", "", str(code or "")).upper()


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def sanitize_hostname(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._ -]", "", str(name or ""))
    clean = re.sub(r"\s+", " ", clean).strip()[:40].strip()
    return clean or "unknown"


def client_ip(request: Request) -> str:
    """The caller's address. Behind Caddy the socket peer is loopback and the
    real address is the last X-Forwarded-For entry (Caddy sets it and does not
    trust a client-sent one)."""
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1", "") or peer.startswith("127."):
        xff = request.headers.get("X-Forwarded-For", "")
        last = xff.split(",")[-1].strip() if xff else ""
        if last:
            return last
    return peer or "unknown"


def rate_limited(ip: str) -> bool:
    """Sliding window: REDEEM_LIMIT attempts per REDEEM_WINDOW_S per address."""
    now = time.monotonic()
    hits = _redeem_hits.setdefault(ip, deque())
    while hits and now - hits[0] > REDEEM_WINDOW_S:
        hits.popleft()
    if len(hits) >= REDEEM_LIMIT:
        return True
    hits.append(now)
    if len(_redeem_hits) > 10000:  # drop idle addresses
        for k in [k for k, v in _redeem_hits.items() if not v or now - v[-1] > REDEEM_WINDOW_S]:
            _redeem_hits.pop(k, None)
    return False


# ── Settings and latest ─────────────────────────────────────────────────────

def raven_art() -> str:
    try:
        return RAVEN_PATH.read_text(encoding="ascii").rstrip("\n")
    except OSError:
        return ""


def build_settings(facts: dict | None, dom: str) -> dict:
    """The settings.json Munin Code runs with. No key: the launcher passes it
    in MUNIN_API_KEY."""
    backbone = (facts or {}).get("backbone") or {}
    window = backbone.get("context_window")
    if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
        window = DEFAULT_CONTEXT_WINDOW
    vision = backbone.get("vision")
    if not isinstance(vision, bool):
        vision = True
    display = backbone.get("display")
    name = f"{PRODUCT.name} ({display})" if isinstance(display, str) and display.strip() else PRODUCT.name
    ui = {
        "customBannerTitle": "Munin Code",
        "customBannerSubtitle": "powered by Qwen Code",
        "hideTips": False,
    }
    art = raven_art()
    if art and not PRODUCT.logo:
        ui["customAsciiArt"] = art
    return {
        "modelProviders": {"openai": [{
            "id": "munin",
            "name": name,
            "envKey": "MUNIN_API_KEY",
            "baseUrl": f"https://api.{dom}/v1",
            "generationConfig": {
                "contextWindowSize": window,
                "modalities": {"image": vision},
            },
        }]},
        "security": {"auth": {"selectedType": "openai"}},
        "model": {"name": "munin", "catalogRefresh": False},
        "privacy": {"usageStatisticsEnabled": False},
        "general": {"enableAutoUpdate": False},
        "ui": ui,
    }


def _read_record() -> dict | None:
    try:
        rec = json.loads((MIRROR_DIR / "latest.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not _VERSION_RE.match(str(rec.get("version", ""))):
        return None
    if not (MIRROR_DIR / rec["version"]).is_dir():
        return None
    return rec


def latest_public(dom: str) -> dict | None:
    """latest.json as served: the stored record with download URLs."""
    rec = _read_record()
    if rec is None:
        return None
    version = rec["version"]
    assets = {}
    for plat, a in (rec.get("assets") or {}).items():
        assets[plat] = {
            "url": f"https://{dom}/munin-code/files/{version}/{a['name']}",
            "sha256": a["sha256"],
            "size": a["size"],
        }
    return {"version": version, "tag": rec.get("tag"),
            "promoted_at": rec.get("promoted_at"), "assets": assets}


# ── Mirror ──────────────────────────────────────────────────────────────────

def _valid_approved(body) -> dict | None:
    """The cluster's approval, checked before any of it names a path."""
    if not isinstance(body, dict):
        return None
    version, tag = str(body.get("version", "")), str(body.get("tag", ""))
    if not _VERSION_RE.match(version) or not _TAG_RE.match(tag):
        return None
    assets = body.get("assets")
    if not isinstance(assets, dict):
        return None
    out = {}
    for plat, name in ASSETS.items():
        a = assets.get(plat)
        if not isinstance(a, dict) or a.get("name") != name:
            return None
        sha = str(a.get("sha256", "")).lower()
        if not _SHA_RE.match(sha):
            return None
        out[plat] = {"name": name, "sha256": sha}
    return {"version": version, "tag": tag, "assets": out}


def _download_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True,
                             timeout=httpx.Timeout(60.0, connect=15.0))


async def _download(client: httpx.AsyncClient, url: str, dest: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    async with client.stream("GET", url) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        with open(dest, "wb") as f:
            async for chunk in r.aiter_bytes(1 << 20):
                size += len(chunk)
                if size > MAX_ASSET_BYTES:
                    raise RuntimeError("file too large")
                h.update(chunk)
                f.write(chunk)
    return h.hexdigest(), size


def _version_key(v: str):
    core = v.split("-")[0]
    return tuple(int(x) for x in core.split(".")), v


def _write_atomic(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def _prune(current: str) -> None:
    versions = [p.name for p in MIRROR_DIR.iterdir() if p.is_dir() and _VERSION_RE.match(p.name)]
    keep = {current}
    for v in sorted(versions, key=_version_key, reverse=True):
        if len(keep) >= KEEP_VERSIONS:
            break
        keep.add(v)
    for v in versions:
        if v not in keep:
            shutil.rmtree(MIRROR_DIR / v, ignore_errors=True)
            log.info("munin-code mirror: pruned %s", v)
    for p in MIRROR_DIR.iterdir():
        if p.is_dir() and p.name.startswith(".staging-"):
            shutil.rmtree(p, ignore_errors=True)


def _mirrored_manifest(version: str) -> dict | None:
    try:
        return json.loads((MIRROR_DIR / version / "manifest.json").read_text())
    except (OSError, ValueError):
        return None


async def mirror_once() -> str:
    """One pass. Returns a short status word (for logs and tests)."""
    async with _mirror_lock:
        try:
            r = await _gw.http_client.get("/api/munin-code/approved", timeout=10.0)
        except Exception as e:
            log.info("munin-code mirror: cluster unreachable: %s: %s", type(e).__name__, e)
            return "unreachable"
        if r.status_code == 404:
            return "none-approved"
        if r.status_code != 200:
            log.warning("munin-code mirror: approved answered HTTP %s", r.status_code)
            return "error"
        try:
            approved = _valid_approved(r.json())
        except ValueError:
            approved = None
        if approved is None:
            log.warning("munin-code mirror: approved.json is malformed, ignored")
            return "error"

        version = approved["version"]
        MIRROR_DIR.mkdir(parents=True, exist_ok=True)
        current = _read_record()
        if current and current.get("version") == version and current.get("tag") == approved["tag"]:
            return "current"

        # Reuse a copy we already hold if its hashes match the approval.
        manifest = _mirrored_manifest(version)
        have = manifest and all(
            (manifest.get(p) or {}).get("sha256") == a["sha256"] for p, a in approved["assets"].items())
        if not have:
            staging = MIRROR_DIR / f".staging-{version}-{uuid.uuid4().hex[:8]}"
            staging.mkdir()
            manifest = {}
            try:
                async with _download_client() as client:
                    for plat, a in approved["assets"].items():
                        url = f"{RELEASE_BASE}/{approved['tag']}/{a['name']}"
                        sha, size = await _download(client, url, staging / a["name"])
                        if sha != a["sha256"]:
                            raise RuntimeError(f"{a['name']}: sha256 {sha} does not match the approved {a['sha256']}")
                        manifest[plat] = {"name": a["name"], "sha256": sha, "size": size}
                (staging / "manifest.json").write_text(json.dumps(manifest, indent=1))
                target = MIRROR_DIR / version
                if target.exists():
                    shutil.rmtree(target)
                os.replace(staging, target)
            except Exception as e:
                shutil.rmtree(staging, ignore_errors=True)
                log.error("munin-code mirror: %s not published: %s: %s", version, type(e).__name__, e)
                return "failed"

        _write_atomic(MIRROR_DIR / "latest.json", {
            "version": version,
            "tag": approved["tag"],
            "promoted_at": _now().isoformat(),
            "assets": manifest,
        })
        log.info("munin-code mirror: latest is now %s", version)
        try:
            _prune(version)
        except OSError as e:
            log.warning("munin-code mirror: prune failed: %s", e)
        return "published"


async def mirror_loop() -> None:
    while True:
        try:
            await mirror_once()
        except Exception as e:  # never let the loop die
            log.error("munin-code mirror pass crashed: %s: %s", type(e).__name__, e, exc_info=True)
        await asyncio.sleep(MIRROR_INTERVAL_S)


# ── Routes ──────────────────────────────────────────────────────────────────

def register(app: FastAPI, gw) -> None:
    """Add the routes. Call before the /api/{path:path} catch-all."""
    global _gw
    _gw = gw

    @app.on_event("startup")
    async def _start_mirror():
        # Embedded mode has no API keys, so no Munin Code either.
        if os.environ.get("MUNIN_CODE_MIRROR_DISABLED") == "1" or gw.EMBEDDED:
            return
        app.state.munin_code_mirror = asyncio.create_task(mirror_loop())

    @app.post("/api/munin-code/connect")
    async def connect(request: Request):
        caller = _gw.browser_caller(request)
        if not caller:
            return _err(401, "unauthorized", "Authentication required.")
        if _gw.api_access.is_disabled(caller.key):
            return _gw.api_access.disabled_response()
        now = _now()
        code = new_code()
        conn = _gw.get_db()
        try:
            conn.execute("DELETE FROM munin_code_codes WHERE expires_at < ?",
                         ((now - timedelta(days=1)).isoformat(),))
            # At most MAX_OPEN_CODES open: a new code retires the oldest.
            open_rows = conn.execute(
                "SELECT code_hash FROM munin_code_codes WHERE user_key = ? AND used_at IS NULL "
                "AND expires_at > ? ORDER BY created_at", (caller.key, now.isoformat())).fetchall()
            for row in open_rows[:max(0, len(open_rows) - MAX_OPEN_CODES + 1)]:
                conn.execute("UPDATE munin_code_codes SET expires_at = ? WHERE code_hash = ?",
                             (now.isoformat(), row["code_hash"]))
            expires = now + CODE_TTL
            conn.execute(
                "INSERT INTO munin_code_codes (code_hash, user_key, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_gw.hash_key(normalize_code(code)), caller.key, now.isoformat(), expires.isoformat()))
            conn.commit()
        finally:
            conn.close()
        dom = domain(request)
        return {
            "code": code,
            "expires_at": expires.isoformat(),
            "linux": f"curl -fsSL https://{dom}/munin-code/install.sh | sh -s -- {code}",
            "windows": ('powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create('
                        f'(irm https://{dom}/munin-code/install.ps1))) -Code {code}"'),
        }

    @app.post("/munin-code/redeem")
    async def redeem(request: Request):
        if rate_limited(client_ip(request)):
            return _err(429, "rate_limited", "Too many attempts. Wait a few minutes and try again.")
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _err(400, "invalid_request", "Send JSON with code, hostname and platform.")
        platform = body.get("platform")
        if platform not in ASSETS:
            return _err(400, "invalid_request", f"platform must be one of {', '.join(ASSETS)}.")
        code = normalize_code(body.get("code"))
        invalid = _err(400, "invalid_code",
                       "This code is not valid. It may have expired or been used already. "
                       f"Get a new one in {PRODUCT.name} Settings.")
        if len(code) != 8 or any(c not in CODE_ALPHABET for c in code):
            return invalid

        key_name = f"Munin Code ({sanitize_hostname(body.get('hostname'))})"
        raw_key = f"sk-munin-{secrets.token_hex(16)}"
        key_id = f"key_{uuid.uuid4().hex[:12]}"
        now = _now().isoformat()
        conn = _gw.get_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT user_key FROM munin_code_codes WHERE code_hash = ? AND used_at IS NULL "
                "AND expires_at > ?", (_gw.hash_key(code), now)).fetchone()
            if not row:
                conn.rollback()
                return invalid
            # The one route that knows its user from the body, so the guard in
            # user_blocks cannot. Refuse, and leave the code unused.
            try:
                blocked = user_blocks.is_blocked(conn, row["user_key"].lower())
            except sqlite3.Error as e:
                log.error("munin-code: cannot read who is blocked: %s", e)
                conn.rollback()
                return user_blocks.unknown_response()
            if blocked:
                conn.rollback()
                return user_blocks.blocked_response()
            # Paused by an admin: refuse, and leave the code unused.
            disabled = conn.execute("SELECT disabled FROM api_access WHERE user_key = ?",
                                    (row["user_key"],)).fetchone()
            if disabled and disabled["disabled"]:
                conn.rollback()
                return _gw.api_access.disabled_response()
            conn.execute(
                "INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key_id, _gw.hash_key(raw_key), raw_key[:16], row["user_key"], key_name, now))
            conn.execute("UPDATE munin_code_codes SET used_at = ?, key_id = ? WHERE code_hash = ?",
                         (now, key_id, _gw.hash_key(code)))
            conn.commit()
        finally:
            conn.close()
        log.info("munin-code: code redeemed, key %s created for %s (%s)", key_id, row["user_key"], platform)
        dom = domain(request)
        return JSONResponse(
            content={
                "api_key": raw_key,
                "key_name": key_name,
                "settings": build_settings(await _gw.get_system_facts(), dom),
                "latest": latest_public(dom),
            },
            headers={"Cache-Control": "no-store"})

    @app.get("/munin-code/settings.json")
    async def settings_json(request: Request):
        return JSONResponse(content=build_settings(await _gw.get_system_facts(), domain(request)),
                            headers={"Cache-Control": "public, max-age=300"})

    @app.get("/munin-code/latest.json")
    async def latest_json(request: Request):
        latest = latest_public(domain(request))
        if latest is None:
            return _err(404, "not_found", "No Munin Code build is available yet.")
        return JSONResponse(content=latest, headers={"Cache-Control": "public, max-age=300"})

    @app.get("/munin-code/files/{version}/{name}")
    async def files(version: str, name: str):
        path = MIRROR_DIR / version / name
        if not _VERSION_RE.match(version) or name not in ASSETS.values() or not path.is_file():
            return _err(404, "not_found", "No such file.")
        media = "application/zip" if name.endswith(".zip") else "application/gzip"
        return FileResponse(path, media_type=media, filename=name,
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})
