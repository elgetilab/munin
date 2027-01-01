"""Blocked users: the truth, the refusal, and telling the rest of Munin.

The table user_blocks here is the truth (docs/adr/0016-embedded-mode.md, "D6 in
detail"). munin-auth and retrieval each hold a copy, because Caddy asks
munin-auth for pages that never pass the gateway, and because a turn runs on in
retrieval without a request.

Refusal: BlockGuard wraps the whole app. It works out who is calling the way
the routes do and refuses a blocked user before any route runs, so a new route
is covered without doing anything. It also holds every running request of a
known user, so a block can close them.

Delivery: a change is sent to every target at once, and a loop per target
compares its list with ours and sends the differences, both ways. That covers a
target that was down, a gateway restart and a restored backup. Everything sent
to a target goes through that target's lock and reads the state just before it
is sent, so an older state never lands on top of a newer one.
"""

import asyncio
import logging
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import api_access
from product import PRODUCT

log = logging.getLogger("api-gateway.user-blocks")

_gw = None  # the main module, set by register()

SYNC_INTERVAL_S = 10.0
# Nobody was ever blocked here. A target may still hold a stale block (a
# restored backup), so it is asked, only less often.
IDLE_INTERVAL_S = 60.0
# How long the admin's request waits for the targets.
CONFIRM_WAIT_S = 5.0
# Longer than that on purpose: a slow target must get to finish its answer.
TARGET_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
MAX_REASON = 500

# Munin's own keys ("u12") and those a host application will use ("h-abc").
# No capitals: retrieval lowercases keys, so "U12" would be stored as somebody else.
_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")

BLOCKED_ERROR = {"code": "user_blocked", "message": "Your access has been blocked by an admin."}
UNKNOWN_ERROR = {"code": "block_state_unknown",
                 "message": f"{PRODUCT.name} cannot check your access right now. Try again in a moment."}

# Routes that do not look at who is calling. Everything else is refused for a
# blocked user. /munin-code/redeem knows its user from the code in the body and
# checks the block itself.
PUBLIC_PATHS = ("/health", "/api/system")
PUBLIC_PREFIX = "/munin-code/"


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_blocks (
            user_key TEXT PRIMARY KEY,
            blocked INTEGER NOT NULL,
            reason TEXT,
            by TEXT,
            at TEXT NOT NULL
        )
    """)


# ── State ────────────────────────────────────────────────────────────────────
# Read from the database each time. An error is passed on: a caller that took
# "cannot read" for "nobody is blocked" would let people in and, in the sync,
# unblock everybody.

def is_blocked(conn: sqlite3.Connection, *keys: str) -> bool:
    marks = ",".join("?" * len(keys))
    return conn.execute(f"SELECT 1 FROM user_blocks WHERE blocked = 1 AND user_key IN ({marks}) LIMIT 1",
                        keys).fetchone() is not None


# API keys from before user keys name an address (scripts/upgrade.sh converts
# them). Work started with one runs in retrieval under that address, so
# retrieval has to hear of the address too. Revoked keys count: what they
# started may still run.
_ADDRESSES = ("SELECT DISTINCT lower(k.user_email) FROM api_keys k JOIN user_activity a "
              "ON lower(a.address) = lower(k.user_email) "
              "WHERE k.user_email LIKE '%@%' AND lower(a.email) ")


def _addresses(key: str) -> list[str]:
    conn = _gw.get_db()
    try:
        return [r[0] for r in conn.execute(_ADDRESSES + "= ? ORDER BY 1", (key,))]
    finally:
        conn.close()


def _blocked_keys(addresses: bool) -> set[str]:
    blocked = "SELECT user_key FROM user_blocks WHERE blocked = 1"
    conn = _gw.get_db()
    try:
        keys = {r[0] for r in conn.execute(blocked)}
        if addresses:
            keys |= {r[0] for r in conn.execute(f"{_ADDRESSES} IN ({blocked})")}
        return keys
    finally:
        conn.close()


def _interval() -> float:
    try:
        conn = _gw.get_db()
        try:
            used = conn.execute("SELECT 1 FROM user_blocks LIMIT 1").fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return SYNC_INTERVAL_S
    return SYNC_INTERVAL_S if used else IDLE_INTERVAL_S


def _identities(conn: sqlite3.Connection, request: Request) -> set[str]:
    """Every user key this request could act as.

    Both the API key's owner and the forwarded browser identity: most routes
    let the API key decide, but some (/api/keys, the admin routes) read only
    the headers. A caller known by address alone (an API key from before user
    keys) also counts as the user last seen with that address.
    """
    keys = set()
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        row = conn.execute("SELECT user_email FROM api_keys WHERE key_hash = ? AND revoked_at IS NULL",
                           (_gw.hash_key(auth[7:].strip()),)).fetchone()
        if row:
            keys.add(row["user_email"].lower())
    caller = _gw.browser_caller(request)
    if caller:
        keys.add(caller.key.lower())
    for address in [k for k in keys if "@" in k]:
        keys |= {r["email"].lower() for r in conn.execute(
            "SELECT email FROM user_activity WHERE lower(address) = ?", (address,))}
    return keys


def blocked_response(headers: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=403, content={"error": dict(BLOCKED_ERROR)}, headers=headers)


def unknown_response() -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": dict(UNKNOWN_ERROR)}, headers={"Retry-After": "5"})


# ── Refusal ──────────────────────────────────────────────────────────────────

@dataclass(eq=False)
class _Running:
    keys: set[str]
    task: asyncio.Task
    closed: bool = False


_running: set[_Running] = set()


def close_connections(key: str) -> int:
    """End every running request of this user."""
    hit = [r for r in _running if key in r.keys and not r.closed]
    for r in hit:
        r.closed = True
        r.task.cancel()
    return len(hit)


class BlockGuard:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIX):
            return await self.app(scope, receive, send)
        try:
            conn = _gw.get_db()
            try:
                keys = _identities(conn, Request(scope))
                blocked = bool(keys) and is_blocked(conn, *keys)
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as e:
            log.error("cannot read who is blocked, refusing %s %s: %s: %s",
                      scope.get("method"), path, type(e).__name__, e)
            return await unknown_response()(scope, receive, send)
        if blocked:
            return await blocked_response()(scope, receive, send)
        if not keys:
            return await self.app(scope, receive, send)

        started = False

        async def tracked_send(message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        # No await between the check above and the registration here: a block
        # is either seen by the check or finds this request in _running. The
        # app gets a task of its own so that closing it cannot cancel the
        # server's.
        run = _Running(keys, asyncio.create_task(self.app(scope, receive, tracked_send)))
        _running.add(run)
        try:
            await asyncio.wait({run.task})
        except asyncio.CancelledError:
            run.task.cancel()
            await asyncio.wait({run.task})
            raise
        finally:
            _running.discard(run)
        if run.closed and run.task.cancelled():
            if not started:
                # "close": the rest of an upload is not waited for.
                await blocked_response({"Connection": "close"})(scope, receive, send)
            # Otherwise leave the answer unfinished. The server then drops the
            # connection, so half a file cannot pass for a whole one.
            return
        run.task.result()


# ── Delivery ─────────────────────────────────────────────────────────────────

def _not_the_poll(record: logging.LogRecord) -> bool:
    return "/internal/user-blocks" not in record.getMessage()


# httpx logs every request. The loop asks every few seconds; changes and
# failures are logged here.
logging.getLogger("httpx").addFilter(_not_the_poll)


class TargetError(Exception):
    def __init__(self, message: str, unreachable: bool = False) -> None:
        super().__init__(message)
        self.unreachable = unreachable


@dataclass(eq=False)
class Target:
    name: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    ok: bool | None = None

    @property
    def knows_addresses(self) -> bool:
        """munin-auth has accounts only, and refuses a key with an "@". In
        embedded mode there are no API keys, and two users may have the same
        address, so blocking it would hit the other one."""
        return self.name != "munin-auth" and not _gw.EMBEDDED

    def note(self, error: str | None) -> None:
        """Log a change between working and not working, never a repeat."""
        if error is not None and self.ok is not False:
            log.warning("user blocks: %s cannot be updated (%s), repeating until it can", self.name, error)
        elif error is None and self.ok is False:
            log.info("user blocks: %s is up to date again", self.name)
        self.ok = error is None

    async def call(self, method: str, path: str, **kw) -> dict:
        try:
            if self.name == "munin-auth":
                if not _gw.KB_GATE_TOKEN:
                    raise TargetError("KB_GATE_TOKEN is not set", unreachable=True)
                async with httpx.AsyncClient(base_url=auth_base(_gw.AUTH_CHECK_URL)) as c:
                    r = await c.request(method, path, timeout=TARGET_TIMEOUT,
                                        headers={"Authorization": f"Bearer {_gw.KB_GATE_TOKEN}"}, **kw)
            else:
                # These clients carry X-Munin-Gateway-Token. No identity
                # header: retrieval answers this route only without one.
                client = _gw.standby_client if self.name == "standby backend" else _gw.http_client
                r = await client.request(method, path, timeout=TARGET_TIMEOUT, **kw)
        except httpx.HTTPError as e:
            raise TargetError(type(e).__name__, unreachable=True) from e
        if r.status_code != 200:
            raise TargetError(f"HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise TargetError("unexpected answer")
        return body

    async def blocked(self) -> set[str]:
        keys = (await self.call("GET", "/internal/user-blocks")).get("blocked")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise TargetError("unexpected answer")
        return set(keys)

    async def send(self, key: str) -> bool:
        """Send the current state of one user. Call with the lock held."""
        want = key in _blocked_keys(self.knows_addresses)
        body = await self.call("PUT", f"/internal/user-blocks/{quote(key, safe='')}", json={"blocked": want})
        if body.get("blocked") is not want:
            raise TargetError("unexpected answer")
        return want


_targets: dict[str, Target] = {}
_pushes: set[asyncio.Task] = set()  # asyncio keeps only weak references


def auth_base(check_url: str) -> str:
    """munin-auth's address, from the one setting that already names it."""
    url = httpx.URL(check_url)
    prefix = url.path.removesuffix("/admin/check-role") if url.path.endswith("/admin/check-role") else ""
    return f"{url.scheme}://{url.netloc.decode('ascii')}{prefix}"


def targets() -> list[Target]:
    # In embedded mode munin-auth does not run.
    names = [] if _gw.EMBEDDED else ["munin-auth"]
    names += ["backend"] + (["standby backend"] if _gw.standby_client is not None else [])
    return [_targets.setdefault(n, Target(n)) for n in names]


async def push(target: Target, key: str, blocked: bool) -> bool:
    """Send one change. True when the target now holds what was asked for."""
    async with target.lock:
        try:
            held = await target.send(key) is blocked
            for address in _addresses(key) if target.knows_addresses else ():
                held = await target.send(address) is blocked and held
            return held
        except (TargetError, sqlite3.Error, OSError) as e:
            target.note(str(e) or type(e).__name__)
            return False


async def reconcile(target: Target) -> None:
    """Make the target's list equal to ours."""
    async with target.lock:
        error = None
        try:
            theirs = await target.blocked()
            for key in sorted(theirs ^ _blocked_keys(target.knows_addresses)):
                try:
                    await target.send(key)
                except TargetError as e:
                    error = error or f"{key}: {e}"
                    if e.unreachable:
                        break
        except (TargetError, sqlite3.Error, OSError) as e:
            error = str(e) or type(e).__name__
        target.note(error)


async def sync_loop(target: Target) -> None:
    while True:
        target.wake.clear()
        try:
            await reconcile(target)
        except Exception:  # never let the loop die
            log.exception("user blocks: sync with %s crashed", target.name)
        try:
            await asyncio.wait_for(target.wake.wait(), _interval())
        except asyncio.TimeoutError:
            pass


async def deliver(key: str, blocked: bool) -> list[str]:
    """Tell every target. Returns the names of those that did not confirm within
    CONFIRM_WAIT_S; the ones still at it are not interrupted, and the loop
    repeats a failure."""
    tasks = {}
    for t in targets():
        task = asyncio.create_task(push(t, key, blocked))
        _pushes.add(task)
        task.add_done_callback(_pushes.discard)
        tasks[task] = t.name
        t.wake.set()
    await asyncio.wait(tasks, timeout=CONFIRM_WAIT_S)
    return [name for t, name in tasks.items() if not t.done() or t.exception() or not t.result()]


# ── Routes ───────────────────────────────────────────────────────────────────

def _store(key: str, blocked: bool, reason: str | None, by: str) -> dict:
    conn = _gw.get_db()
    try:
        # Repeating the same state without a reason keeps who, when and why.
        conn.execute(
            "INSERT INTO user_blocks (user_key, blocked, reason, by, at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_key) DO UPDATE SET blocked = excluded.blocked, reason = excluded.reason, "
            "by = excluded.by, at = excluded.at "
            "WHERE user_blocks.blocked != excluded.blocked OR excluded.reason IS NOT NULL",
            (key, int(blocked), reason, by, datetime.now(timezone.utc).isoformat()))
        conn.commit()
        return dict(conn.execute("SELECT * FROM user_blocks WHERE user_key = ?", (key,)).fetchone())
    finally:
        conn.close()


async def change(key: str, blocked: bool, reason, by: str) -> dict | JSONResponse:
    """Block or unblock, close what is open, tell the targets. The answer of
    the routes, here and in host_login.py."""
    if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_REASON):
        return api_access._err(400, "invalid_request", f"reason must be text of at most {MAX_REASON} characters.")
    try:
        row = _store(key, blocked, (reason or "").strip() or None, by)
    except (sqlite3.Error, OSError) as e:
        return _not_stored(key, e)
    # From here on the gateway refuses the user, whatever the targets say.
    closed = close_connections(key) if blocked else 0
    log.info("user %s %s by %s, %d open request(s) closed",
             key, "blocked" if blocked else "unblocked", by, closed)
    waiting = await deliver(key, blocked)
    return {"user_key": key, "blocked": blocked, "reason": row["reason"], "by": row["by"],
            "at": row["at"], "confirmed": not waiting, "waiting": waiting}


def _not_stored(key: str, e: Exception) -> JSONResponse:
    log.error("could not store the block of %s: %s: %s", key, type(e).__name__, e)
    return api_access._err(503, "block_state_unknown", "The change could not be saved. Nothing was changed.")


def register(app: FastAPI, gw) -> None:
    """Add the guard and the admin routes. Call before the /api/{path:path} catch-all."""
    global _gw
    _gw = gw
    _targets.clear()
    _running.clear()
    app.add_middleware(BlockGuard)

    @app.on_event("startup")
    async def _start_sync():
        if os.environ.get("USER_BLOCKS_SYNC_DISABLED") == "1":  # tests drive it by hand
            return
        app.state.user_blocks_sync = [asyncio.create_task(sync_loop(t)) for t in targets()]

    @app.get("/api/admin/user-blocks")
    async def list_blocks(request: Request):
        if not api_access._admin(request):
            return api_access._forbidden()
        conn = _gw.get_db()
        try:
            rows = conn.execute("SELECT * FROM user_blocks WHERE blocked = 1 ORDER BY user_key").fetchall()
        finally:
            conn.close()
        return {"users": {r["user_key"]: {"blocked": True, "reason": r["reason"], "by": r["by"], "at": r["at"]}
                          for r in rows}}

    @app.put("/api/admin/user-blocks/{user_key}")
    async def put_block(request: Request, user_key: str):
        by = api_access._admin(request)
        if not by:
            return api_access._forbidden()
        if not _KEY_RE.fullmatch(user_key):
            return api_access._err(400, "invalid_request", "Unknown user key.")
        body = await api_access._body(request)
        blocked = (body or {}).get("blocked")
        if not isinstance(blocked, bool):
            return api_access._err(400, "invalid_request", "blocked must be true or false.")
        if blocked:
            try:
                conn = _gw.get_db()
                try:
                    own = user_key in _identities(conn, request)
                finally:
                    conn.close()
            except (sqlite3.Error, OSError) as e:
                return _not_stored(user_key, e)
            if own:
                return api_access._err(409, "cannot_block_yourself", "You cannot block yourself.")
        return await change(user_key, blocked, body.get("reason"), by)
