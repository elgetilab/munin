"""Per-user API access: pause, monthly limit override, free tokens, reset.

Admins manage this from the Users tab. Everything here is keyed by the user
key ("u12", the same key usage_log and api_keys store) and is read on every
request, so a change applies at once, without a restart.

quotas.yml stays the global default. A row in api_access wins over it:
  limit        = (unlimited ? none : limit_override ?? quotas.yml) + this month's grants
  used         = weighted API-key tokens since max(month start, reset_at if this month)

Tokens are WEIGHTED: output counts fully, input counts at input_weight
(quotas.yml default.input_weight, 0.1 when absent). Agentic clients resend the
whole context every step and vLLM's prefix cache makes that resent input cheap,
so output is the real GPU cost. Limits and grants are in the same unit.

Two tables:
  api_access   one row per user with settings (disabled, limit_override,
               unlimited, reset_at, note, who changed it and when)
  api_grants   append-only ledger of every admin action (grant, reset,
               disable, enable, limit, own_model), with the month it applies to

A reset never deletes or changes usage_log rows: Credit Munin and the
publication summaries read them. It only moves the start of the window the
quota counts.
"""

import sqlite3
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import own_model
from models import ChangeKeyRequest

_gw = None

MAX_GRANT = 1_000_000_000_000
MAX_LIMIT = 1_000_000_000_000
LEDGER_SHOWN = 10
LIMIT_MODES = ("default", "custom", "unlimited")

DISABLED_ERROR = {"code": "api_disabled", "message": "API access paused by an admin."}


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS api_access (
            user_key TEXT PRIMARY KEY,
            disabled INTEGER NOT NULL DEFAULT 0,
            limit_override INTEGER,
            unlimited INTEGER NOT NULL DEFAULT 0,
            reset_at TEXT,
            note TEXT,
            updated_by TEXT,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS api_grants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            tokens INTEGER,
            month TEXT NOT NULL,
            reason TEXT,
            by TEXT,
            at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_api_grants_user_month ON api_grants(user_key, month);
    """)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def month_start(now: datetime | None = None) -> datetime:
    return (now or _now()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_label(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y-%m")


def _row(conn: sqlite3.Connection, user_key: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM api_access WHERE user_key = ?", (user_key,)).fetchone()


def is_disabled(user_key: str) -> bool:
    conn = _gw.get_db()
    try:
        row = conn.execute("SELECT disabled FROM api_access WHERE user_key = ?", (user_key,)).fetchone()
    finally:
        conn.close()
    return bool(row and row["disabled"])


def disabled_response() -> JSONResponse:
    return JSONResponse(status_code=403, content={"error": dict(DISABLED_ERROR)})


def limit_mode(row) -> str:
    if row is None:
        return "default"
    if row["unlimited"]:
        return "unlimited"
    if row["limit_override"] is not None:
        return "custom"
    return "default"


def raw_tokens(conn: sqlite3.Connection, user_key: str, since: str) -> tuple[int, int]:
    """Raw (input, output) API-key tokens since `since`.

    A row with no input/output split (both 0 or NULL) but a tokens_total, from
    older logging or a response whose usage carried only total_tokens, counts
    its total as input. That is the cheap side, so such rows are not punished
    at full weight, while they still count for something.
    """
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN COALESCE(tokens_input, 0) = 0 AND COALESCE(tokens_output, 0) = 0 "
        "THEN COALESCE(tokens_total, 0) ELSE COALESCE(tokens_input, 0) END), 0) AS i, "
        "COALESCE(SUM(COALESCE(tokens_output, 0)), 0) AS o "
        "FROM usage_log WHERE user_email = ? AND timestamp >= ? AND source = 'api_key'",
        (user_key, since),
    ).fetchone()
    return int(row["i"]), int(row["o"])


def weighted(tokens_in: int, tokens_out: int, weight: float) -> int:
    """Quota tokens: output in full plus input at `weight`, rounded."""
    return int(round(tokens_out + tokens_in * weight))


def quota(conn: sqlite3.Connection, user_key: str, email: str, now: datetime | None = None) -> dict:
    """The effective API quota for one user this month.

    The single source for check_rate_limits, /api/usage/me and the admin
    endpoints. limit and remaining are None when the user has no limit.
    """
    now = now or _now()
    start = month_start(now)
    month = month_label(now)
    row = _row(conn, user_key)
    mode = limit_mode(row)
    # In embedded mode the host decides who has which address, so it lifts no limit.
    yaml_q = _gw.get_user_quotas(user_key if _gw.EMBEDDED else email)

    if mode == "unlimited":
        base = None
    elif mode == "custom":
        base = int(row["limit_override"])
    elif yaml_q.get("unlimited"):
        base = None
    else:
        base = int(yaml_q["tokens_per_month"])

    granted = conn.execute(
        "SELECT COALESCE(SUM(tokens), 0) AS t FROM api_grants WHERE user_key = ? AND month = ? AND kind = 'grant'",
        (user_key, month),
    ).fetchone()["t"]

    since = start.isoformat()
    reset_at = row["reset_at"] if row else None
    if reset_at and reset_at > since:
        since = reset_at
    else:
        reset_at = None  # a reset from an earlier month no longer matters
    tokens_in, tokens_out = raw_tokens(conn, user_key, since)
    weight = _gw.input_weight()
    used = weighted(tokens_in, tokens_out, weight)

    limit = None if base is None else base + granted
    return {
        "month": month,
        "disabled": bool(row and row["disabled"]),
        "limit_mode": mode,
        "unlimited": base is None,
        "base_limit": base,
        "default_limit": None if yaml_q.get("unlimited") else int(yaml_q["tokens_per_month"]),
        "granted": granted,
        "limit": limit,
        "used": used,
        "tokens_input": tokens_in,
        "tokens_output": tokens_out,
        "input_weight": weight,
        "remaining": None if limit is None else max(0, limit - used),
        "since": since,
        "reset_at": reset_at,
        "note": (row["note"] if row else None) or "",
        "updated_by": row["updated_by"] if row else None,
        "updated_at": row["updated_at"] if row else None,
    }


def _ledger(conn: sqlite3.Connection, user_key: str, kind: str, by: str,
            tokens: int | None = None, reason: str | None = None) -> None:
    now = _now()
    conn.execute(
        "INSERT INTO api_grants (user_key, kind, tokens, month, reason, by, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_key, kind, tokens, month_label(now), (reason or "").strip()[:500] or None, by, now.isoformat()),
    )


def _upsert(conn: sqlite3.Connection, user_key: str, by: str, **fields) -> None:
    conn.execute("INSERT OR IGNORE INTO api_access (user_key) VALUES (?)", (user_key,))
    fields.update(updated_by=by, updated_at=_now().isoformat())
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE api_access SET {cols} WHERE user_key = ?", (*fields.values(), user_key))


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _forbidden() -> JSONResponse:
    return _err(403, "forbidden", "Admin access required.")


def _admin(request: Request) -> str | None:
    """The acting admin's address, or None when the caller is not an admin."""
    email = request.headers.get("X-Munin-Email")
    if not email or not _gw.is_admin(request):
        return None
    return email


def _valid_key(user_key: str) -> bool:
    return bool(user_key) and len(user_key) <= 320 and user_key.strip() == user_key


async def _address(conn: sqlite3.Connection, user_key: str, hint: str | None) -> str:
    """The user's address, for the quotas.yml override lookup."""
    if not _gw.EMBEDDED and not _gw._USER_KEY_RE.match(user_key):
        return user_key
    owner = await _gw.resolve_key_owner(user_key)
    if owner and owner.email != user_key:
        return owner.email
    known = _gw._known_addresses(conn).get(user_key)
    return known or (hint or "").strip() or user_key


async def _detail(conn: sqlite3.Connection, user_key: str, hint: str | None) -> dict:
    q = quota(conn, user_key, await _address(conn, user_key, hint))
    rows = conn.execute(
        "SELECT kind, tokens, month, reason, by, at FROM api_grants WHERE user_key = ? "
        "ORDER BY id DESC LIMIT ?", (user_key, LEDGER_SHOWN)).fetchall()
    keys = [{**dict(r), "name": r["name"] or "", "own_model_only": bool(r["own_model_only"])} for r in conn.execute(
        "SELECT id, key_prefix, name, created_at, last_used_at, own_model_only FROM api_keys "
        "WHERE user_email = ? AND revoked_at IS NULL ORDER BY created_at DESC", (user_key,))]
    return {"user_key": user_key, **q, "active_keys": len(keys), "keys": keys, "ledger": [dict(r) for r in rows]}


async def _body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _tokens(value, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= maximum else None


# ── Routes ───────────────────────────────────────────────────────────────────

def register(app: FastAPI, gw) -> None:
    """Add the admin routes. Call before the /api/{path:path} catch-all."""
    global _gw
    _gw = gw

    @app.get("/api/admin/api-access")
    async def list_access(request: Request):
        """API use this month for every user who has some, or has settings."""
        if not _admin(request):
            return _forbidden()
        conn = _gw.get_db()
        try:
            start = month_start().isoformat()
            keys = {r["user_email"] for r in conn.execute(
                "SELECT DISTINCT user_email FROM usage_log WHERE timestamp >= ? AND source = 'api_key'",
                (start,))}
            keys |= {r["user_key"] for r in conn.execute("SELECT user_key FROM api_access")}
            addresses = _gw._known_addresses(conn)
            users = {}
            for key in sorted(keys):
                q = quota(conn, key, addresses.get(key, key))
                users[key] = {k: q[k] for k in ("disabled", "limit_mode", "unlimited", "limit", "used", "granted",
                                                "tokens_input", "tokens_output")}
        finally:
            conn.close()
        return {"month": month_label(), "input_weight": _gw.input_weight(), "users": users}

    @app.get("/api/admin/api-access/{user_key}")
    async def get_access(request: Request, user_key: str):
        if not _admin(request):
            return _forbidden()
        if not _valid_key(user_key):
            return _err(400, "invalid_request", "Unknown user key.")
        conn = _gw.get_db()
        try:
            return await _detail(conn, user_key, request.query_params.get("email"))
        finally:
            conn.close()

    @app.put("/api/admin/api-access/{user_key}")
    async def put_access(request: Request, user_key: str):
        by = _admin(request)
        if not by:
            return _forbidden()
        if not _valid_key(user_key):
            return _err(400, "invalid_request", "Unknown user key.")
        body = await _body(request)
        if body is None:
            return _err(400, "invalid_request", "Send a JSON object.")
        reason = body.get("reason") if isinstance(body.get("reason"), str) else None

        fields: dict = {}
        if "disabled" in body:
            if not isinstance(body["disabled"], bool):
                return _err(400, "invalid_request", "disabled must be true or false.")
            fields["disabled"] = int(body["disabled"])
        if "limit_mode" in body:
            mode = body["limit_mode"]
            if mode not in LIMIT_MODES:
                return _err(400, "invalid_request", "limit_mode must be default, custom or unlimited.")
            if mode == "custom":
                limit = _tokens(body.get("limit"), MAX_LIMIT)
                if limit is None:
                    return _err(400, "invalid_request", "A custom limit must be a whole number of tokens above 0.")
                fields.update(limit_override=limit, unlimited=0)
            else:
                fields.update(limit_override=None, unlimited=int(mode == "unlimited"))
        if "note" in body:
            if body["note"] is not None and not isinstance(body["note"], str):
                return _err(400, "invalid_request", "note must be text.")
            fields["note"] = (body["note"] or "").strip()[:500] or None

        conn = _gw.get_db()
        try:
            before = _row(conn, user_key)
            was_disabled = bool(before and before["disabled"])
            was_mode = limit_mode(before)
            was_limit = before["limit_override"] if before else None
            if fields:
                _upsert(conn, user_key, by, **fields)
            if "disabled" in fields and bool(fields["disabled"]) != was_disabled:
                _ledger(conn, user_key, "disable" if fields["disabled"] else "enable", by, reason=reason)
            if "limit_mode" in body:
                now_row = _row(conn, user_key)
                if limit_mode(now_row) != was_mode or now_row["limit_override"] != was_limit:
                    _ledger(conn, user_key, "limit", by,
                            tokens=now_row["limit_override"],
                            reason=f"{limit_mode(now_row)}" + (f": {reason}" if reason else ""))
            conn.commit()
            return await _detail(conn, user_key, request.query_params.get("email"))
        finally:
            conn.close()

    @app.patch("/api/admin/api-access/{user_key}/keys/{key_id}")
    async def change_key(request: Request, user_key: str, key_id: str, body: ChangeKeyRequest):
        """The switch "only our own model" of one key, as its owner has it (PATCH /api/keys)."""
        by = _admin(request)
        if not by:
            return _forbidden()
        if not _valid_key(user_key):
            return _err(400, "invalid_request", "Unknown user key.")
        conn = _gw.get_db()
        try:
            key = conn.execute("SELECT key_prefix, own_model_only FROM api_keys WHERE id = ?", (key_id,)).fetchone()
            if not own_model.set_switch(conn, key_id, user_key, body.own_model_only):
                return _err(404, "not_found", "Key not found.")
            if bool(key["own_model_only"]) != body.own_model_only:
                _ledger(conn, user_key, "own_model", by,
                        reason=f"{key['key_prefix']}: {'on' if body.own_model_only else 'off'}")
            conn.commit()
            return await _detail(conn, user_key, request.query_params.get("email"))
        finally:
            conn.close()

    @app.post("/api/admin/api-access/{user_key}/grant")
    async def grant(request: Request, user_key: str):
        by = _admin(request)
        if not by:
            return _forbidden()
        if not _valid_key(user_key):
            return _err(400, "invalid_request", "Unknown user key.")
        body = await _body(request)
        tokens = _tokens((body or {}).get("tokens"), MAX_GRANT)
        if tokens is None:
            return _err(400, "invalid_request", "tokens must be a whole number above 0.")
        reason = body.get("reason") if isinstance(body.get("reason"), str) else None
        conn = _gw.get_db()
        try:
            conn.execute("INSERT OR IGNORE INTO api_access (user_key) VALUES (?)", (user_key,))
            _ledger(conn, user_key, "grant", by, tokens=tokens, reason=reason)
            conn.commit()
            return await _detail(conn, user_key, request.query_params.get("email"))
        finally:
            conn.close()

    @app.post("/api/admin/api-access/{user_key}/reset")
    async def reset(request: Request, user_key: str):
        by = _admin(request)
        if not by:
            return _forbidden()
        if not _valid_key(user_key):
            return _err(400, "invalid_request", "Unknown user key.")
        body = await _body(request) or {}
        reason = body.get("reason") if isinstance(body.get("reason"), str) else None
        conn = _gw.get_db()
        try:
            now = _now().isoformat()
            _upsert(conn, user_key, by, reset_at=now)
            _ledger(conn, user_key, "reset", by, reason=reason)
            conn.commit()
            return await _detail(conn, user_key, request.query_params.get("email"))
        finally:
            conn.close()
