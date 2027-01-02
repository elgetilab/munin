"""Embedded mode: a host application signs its users in.

docs/adr/0016-embedded-mode.md, "D6 in detail". Off unless MUNIN_EMBEDDED=1;
then nothing here is registered and the gateway behaves as if this file did
not exist.

A request: HostLogin is the outermost layer. It removes every identity header
that came in, checks the host's secret, looks the user up and writes the
headers munin-auth writes in Munin itself. The routes, the quota and the block
guard behind it work unchanged and cannot see what the client sent.

The directory: the host's server registers its users under /host/users. Name,
address, groups and admin rights come only from there, never from a request.

Who is this: /host/check-role answers retrieval in munin-auth's form, because
munin-auth does not run in embedded mode. /auth/me answers the page the same way.

The page itself: host_page.py.
"""

import hmac
import logging
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import api_access
import host_page
from product import PRODUCT
import user_blocks
from api_access import _err

log = logging.getLogger("api-gateway.host-login")

_gw = None  # the main module, set by register()

MIN_TOKEN = 32
MAX_NAME = 200
MAX_ADDRESS = 254
MAX_GROUPS = 100

HOST_TOKEN, HOST_USER = b"x-munin-host-token", b"x-munin-host-user"
# All of Munin's own headers, not only today's identity headers: none of them
# is a browser's to send.
OURS = b"x-munin-"
OWN_MODEL_ONLY = b"x-munin-own-model-only"

OPEN_PATHS = ("/health", "/api/system")
CHECK_ROLE = "/host/check-role"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# API keys, what hands them out, and their limits and pause.
REFUSED = ("/api/keys", "/api/munin-code", "/munin-code", "/api/admin/api-access")

ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
ID_RULE = ("An id has 1 to 64 characters: a-z, 0-9, '.', '_' and '-', the first one a letter or a digit. "
           "Capital letters are refused, because two ids that differ only in them would share data.")
_ADDRESS_RE = re.compile(r"[!-?A-~]+@[!-?A-~]+")     # printable ASCII with one "@"
_ORIGIN_RE = re.compile(r"(https?)://([a-z0-9._-]+|\[[0-9a-f:.]+\])(?::(\d{1,5}))?")


# ── Settings ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True, repr=False)     # no repr: it would show the secrets
class Settings:
    tokens: tuple[bytes, ...]
    origins: frozenset[str]
    base: str       # the path the host gives Munin, with a slash at both ends


def _origin(text: str, setting: str = "MUNIN_HOST_ORIGIN") -> str:
    m = _ORIGIN_RE.fullmatch(text.strip().lower())
    if not m:
        raise ValueError(f"{setting}: {text.strip()!r} is not an origin. Give scheme and host without "
                         "a path or a slash at the end, for example https://lab.example.edu")
    scheme, host, port = m.groups()
    # Browsers leave the standard port out of Origin.
    return f"{scheme}://{host}" + (f":{port}" if port and port != {"http": "80", "https": "443"}[scheme] else "")


def _base(text: str, origins: frozenset[str]) -> str:
    """The path in MUNIN_PUBLIC_URL. It is written into the page, hence the narrow pattern."""
    m = re.fullmatch(r"([^/\s]+//[^/\s]+)((?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+)/?", text)
    if not m:
        raise ValueError(f"MUNIN_PUBLIC_URL: {text!r} is not the host's address with the path for Munin, "
                         "for example https://lab.example.edu/munin. The path may contain letters, digits and _ . ~ -, "
                         "and no part of it may begin with a dot")
    if m[2].split("/")[1] in host_page.OWN:
        raise ValueError(f"MUNIN_PUBLIC_URL: the path must not begin with /{m[2].split('/')[1]}, which is an address of "
                         "Munin's own. Choose another one, for example /munin")
    if _origin(m[1], "MUNIN_PUBLIC_URL") not in origins:
        raise ValueError(f"MUNIN_PUBLIC_URL: {m[1]} is not one of the addresses in MUNIN_HOST_ORIGIN")
    return m[2] + "/"


def load(env) -> Settings | None:
    """None when embedded mode is off. ValueError says what is wrong, without a secret in it."""
    switch = (env.get("MUNIN_EMBEDDED") or "").strip().lower()
    if switch in ("", "0", "false", "no", "off"):
        return None
    if switch not in ("1", "true", "yes", "on"):
        # Taken for "off", it would trust identity headers from the host's proxy.
        raise ValueError("MUNIN_EMBEDDED must be 1 or empty")
    names = ("MUNIN_HOST_TOKEN", "MUNIN_GATEWAY_TOKEN", "KB_GATE_TOKEN")
    value = {n: (env.get(n) or "").strip() for n in (*names, "MUNIN_HOST_TOKEN_NEXT", "MUNIN_HOST_ORIGIN",
                                                       "MUNIN_PUBLIC_URL")}
    missing = [n for n in (*names, "MUNIN_HOST_ORIGIN", "MUNIN_PUBLIC_URL") if not value[n]]
    if missing:
        raise ValueError(f"MUNIN_EMBEDDED=1 also needs {', '.join(missing)}")
    for n in (*names, "MUNIN_HOST_TOKEN_NEXT"):
        if not re.fullmatch(r"[!-~]*", value[n]):
            raise ValueError(f"{n} may contain only printable ASCII characters and no spaces")
    for n in ("MUNIN_HOST_TOKEN", "MUNIN_HOST_TOKEN_NEXT"):
        if value[n] and len(value[n]) < MIN_TOKEN:
            raise ValueError(f"{n} needs at least {MIN_TOKEN} characters (openssl rand -hex 32)")
    if len({value[n] for n in names}) < 3 or value["MUNIN_HOST_TOKEN_NEXT"] in (
            value["MUNIN_GATEWAY_TOKEN"], value["KB_GATE_TOKEN"]):
        raise ValueError("MUNIN_HOST_TOKEN, MUNIN_GATEWAY_TOKEN and KB_GATE_TOKEN must all be different")
    origins = frozenset(_origin(o) for o in value["MUNIN_HOST_ORIGIN"].split(",") if o.strip())
    if not origins:
        raise ValueError("MUNIN_HOST_ORIGIN names no origin")
    return Settings(tuple(value[n].encode() for n in ("MUNIN_HOST_TOKEN", "MUNIN_HOST_TOKEN_NEXT") if value[n]),
                    origins, _base(value["MUNIN_PUBLIC_URL"], origins))


# ── Directory ────────────────────────────────────────────────────────────────

def init_schema(conn: sqlite3.Connection) -> None:
    # Ids as the host sends them; "h-" and "hg-" are added on the way out. A
    # group has one name, the last one the host sent for it.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS host_users (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT,
            admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_host_users_email ON host_users(email);

        CREATE TABLE IF NOT EXISTS host_groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS host_user_groups (
            user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            PRIMARY KEY (user_id, group_id)
        );
    """)


@dataclass(frozen=True)
class HostUser:
    id: str
    name: str
    email: str | None
    admin: bool
    created_at: str
    updated_at: str
    groups: tuple[tuple[str, str], ...]     # (id, name), in the host's order

    @property
    def key(self) -> str:
        return f"h-{self.id}"

    @property
    def role(self) -> str:
        return "admin" if self.admin else "user"

    @property
    def group(self) -> str | None:
        """The first group, for the statistics that know only one."""
        return f"hg-{self.groups[0][0]}" if self.groups else None


def _find(column: str, value: str) -> HostUser | None:
    """The one user with this id or address. Raises when the database cannot be read."""
    conn = _gw.get_db()
    try:
        # One statement, so a change in between cannot mix two states.
        rows = conn.execute(
            "SELECT u.*, g.id AS gid, g.name AS gname FROM host_users u "
            "LEFT JOIN host_user_groups m ON m.user_id = u.id LEFT JOIN host_groups g ON g.id = m.group_id "
            f"WHERE u.{column} = ? ORDER BY m.position", (value,)).fetchall()
    finally:
        conn.close()
    if len({r["id"] for r in rows}) != 1:
        return None     # nobody, or an address that two people share
    u = rows[0]
    return HostUser(u["id"], u["name"], u["email"], bool(u["admin"]), u["created_at"], u["updated_at"],
                    tuple((r["gid"], r["gname"]) for r in rows if r["gid"] is not None))


def find(who: str) -> HostUser | None:
    """The user with this stored key ("h-abc") or address."""
    who = who.strip().lower()
    if "@" in who:
        return _find("email", who)
    return _find("id", who[2:]) if who.startswith("h-") else None


def everybody() -> list[dict]:
    """For the admin page, by name. Raises when the database cannot be read."""
    conn = _gw.get_db()
    try:
        # One statement, as in _find.
        rows = conn.execute(
            "SELECT u.*, g.name AS gname, COALESCE(b.blocked, 0) AS blocked FROM host_users u "
            "LEFT JOIN host_user_groups m ON m.user_id = u.id LEFT JOIN host_groups g ON g.id = m.group_id "
            "LEFT JOIN user_blocks b ON b.user_key = 'h-' || u.id ORDER BY u.id, m.position").fetchall()
    finally:
        conn.close()
    users: dict[str, dict] = {}
    for r in rows:
        u = users.setdefault(r["id"], {
            "key": f"h-{r['id']}", "name": r["name"], "email": r["email"], "groups": [], "admin": bool(r["admin"]),
            "blocked": bool(r["blocked"]), "created_at": r["created_at"], "updated_at": r["updated_at"]})
        if r["gname"] is not None:
            u["groups"].append(r["gname"])
    return sorted(users.values(), key=lambda u: (u["name"].casefold(), u["key"]))


def owner(user_key: str):
    """What munin-auth answers in Munin itself, see resolve_key_owner."""
    u = find(user_key)
    return u and _gw.Caller(key=u.key, email=u.email or u.key, name=u.name, role=u.role, group=u.group)


def _save(user_id: str, name: str, email: str | None, admin: bool, groups: list[tuple[str, str]]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn = _gw.get_db()
    try:
        with conn:      # all of it or nothing
            conn.execute(
                "INSERT INTO host_users (id, name, email, admin, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name, email = excluded.email, "
                "admin = excluded.admin, updated_at = excluded.updated_at",
                (user_id, name, email, int(admin), now, now))
            conn.executemany("INSERT INTO host_groups (id, name) VALUES (?, ?) "
                             "ON CONFLICT(id) DO UPDATE SET name = excluded.name", groups)
            conn.execute("DELETE FROM host_user_groups WHERE user_id = ?", (user_id,))
            conn.executemany("INSERT INTO host_user_groups (user_id, group_id, position) VALUES (?, ?, ?)",
                             [(user_id, gid, i) for i, (gid, _) in enumerate(groups)])
    finally:
        conn.close()


def _unreadable(e: Exception) -> JSONResponse:
    log.error("the directory of host users cannot be used: %s: %s", type(e).__name__, e)
    return JSONResponse(status_code=503, headers={"Retry-After": "5"}, content={"error": {
        "code": "directory_unavailable", "message": f"{PRODUCT.name} cannot look up its users right now. Try again in a moment."}})


# ── Every request ────────────────────────────────────────────────────────────

def no_api_keys() -> JSONResponse:
    return _err(403, "not_in_embedded_mode", "API keys are not available in this installation.")


def _under(path: str, *roots: str) -> bool:
    return any(path == r or path.startswith(r + "/") for r in roots)


class HostLogin:
    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":     # the gateway has no websockets
            return await send({"type": "websocket.close", "code": 1008})
        answer = self._check(scope)
        if isinstance(answer, JSONResponse):
            return await answer(scope, receive, send)
        await self.app({**scope, "headers": answer}, receive, send)

    def _is_host(self, sent: list[bytes]) -> bool:
        # Compared with every accepted secret, so the time says nothing about which one matched.
        hits = [hmac.compare_digest(sent[0], t) for t in self.settings.tokens] if len(sent) == 1 else []
        return any(hits)

    def _check(self, scope) -> JSONResponse | list[tuple[bytes, bytes]]:
        """A refusal, or the headers the app gets to see."""
        path, method = scope["path"], scope["method"]
        # "/api/keys%0A" is not "/api/keys" below, but a route's pattern takes it for that.
        if any(unicodedata.category(c) == "Cc" for c in path):
            return _gw.invalid_path()
        headers = [(k.lower(), v) for k, v in scope["headers"]]

        def values(name: bytes) -> list[bytes]:
            return [v for k, v in headers if k == name]

        # Without Authorization too: no route behind this layer accepts an API key.
        # "Only the own model" is a wish of the page that asks, not an identity.
        clean = [(k, v) for k, v in headers
                 if (not k.startswith(OURS) or k == OWN_MODEL_ONLY) and k != b"authorization"]

        if path in OPEN_PATHS and method in SAFE_METHODS:
            return clean

        if path == CHECK_ROLE:
            wanted = f"Bearer {_gw.KB_GATE_TOKEN.strip()}".encode()
            sent = values(b"authorization")
            if len(sent) != 1 or not hmac.compare_digest(sent[0], wanted):
                return _err(401, "unauthorized", f"This address is for {PRODUCT.name}'s own services.")
            if len(clean) + 1 != len(headers):      # through the host's proxy
                return _err(404, "not_found", "Not found.")
            return clean

        is_host = self._is_host(values(HOST_TOKEN))
        if _under(path, "/host"):
            if not is_host:
                return _err(401, "host_required", "This address is for the host application's server.")
            if any(k.startswith(OURS) and k != HOST_TOKEN for k, _ in headers):
                # A user's request that the host passed on by mistake.
                return _err(404, "not_found", "Not found.")
            return clean

        if any(v.strip().lower().startswith(b"bearer") for v in values(b"authorization")) or _under(path, *REFUSED):
            return no_api_keys()
        if not is_host:
            return _err(401, "host_required", f"Open {PRODUCT.name} through the application it is part of.")
        if method not in SAFE_METHODS:
            origin = values(b"origin")
            if len(origin) != 1 or origin[0].decode("latin-1").lower() not in self.settings.origins:
                return _err(403, "wrong_origin", "This change did not come from the application's own page.")
        if method in host_page.READ and host_page.is_file(path):
            return clean        # the same for everybody, so nobody is looked up
        sent = values(HOST_USER)
        user_id = sent[0].decode("latin-1") if len(sent) == 1 else ""
        if not ID_RE.fullmatch(user_id):
            return _err(400, "invalid_request", f"X-Munin-Host-User must name one user. {ID_RULE}")
        try:
            user = _find("id", user_id)
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)
        if user is None:
            return _err(403, "unknown_user", f"This user has not been registered with {PRODUCT.name}.")
        identity = [(b"x-munin-user", user.key.encode()),
                    # Without an address the key stands in, as for every other caller.
                    (b"x-munin-email", (user.email or user.key).encode()),
                    (b"x-munin-name", user.name.encode()),
                    (b"x-munin-role", user.role.encode())]
        if user.group:
            identity.append((b"x-munin-group", user.group.encode()))
        return clean + identity


# ── Routes ───────────────────────────────────────────────────────────────────

# Direction marks that make a name read as another one. The joiners some
# scripts and emoji need are not in it.
_TRICKS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _name(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be text and not empty.")
    if len(value) > MAX_NAME:
        raise ValueError(f"{what} can have at most {MAX_NAME} characters.")
    if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in _TRICKS for c in value):
        raise ValueError(f"{what} contains control characters.")
    return value.strip()


def _only(body: dict, allowed: tuple[str, ...], what: str) -> None:
    # The entry is replaced as a whole, so a misspelt field would silently take something away.
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise ValueError(f"{what} has unknown fields. Allowed: {', '.join(allowed)}.")


def parse_entry(body) -> tuple[str, str | None, bool, list[tuple[str, str]]]:
    """name, address, admin, groups. ValueError says what is wrong."""
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object.")
    _only(body, ("name", "email", "admin", "groups"), "The entry")
    name = _name(body.get("name"), "name")
    email = body.get("email")
    if email is not None:
        if not isinstance(email, str) or len(email) > MAX_ADDRESS or not _ADDRESS_RE.fullmatch(email):
            raise ValueError(f"email must be one address in ASCII with at most {MAX_ADDRESS} characters, or null.")
        email = email.lower()
    admin = body.get("admin", False)
    if not isinstance(admin, bool):
        raise ValueError("admin must be true or false.")
    raw = body.get("groups", [])
    if not isinstance(raw, list) or len(raw) > MAX_GROUPS:
        raise ValueError(f"groups must be a list of at most {MAX_GROUPS} groups.")
    groups: dict[str, str] = {}
    for g in raw:
        if not isinstance(g, dict):
            raise ValueError("Each group needs an id and a name.")
        _only(g, ("id", "name"), "A group")
        gid = g.get("id")
        if not isinstance(gid, str) or not ID_RE.fullmatch(gid):
            raise ValueError(f"A group has an id that is not allowed. {ID_RULE}")
        if gid in groups:
            raise ValueError(f"The group {gid} is named twice.")
        groups[gid] = _name(g.get("name"), "A group's name")
    return name, email, admin, list(groups.items())


async def _json(request: Request):
    try:
        return await request.json()
    except (ValueError, RecursionError):    # not JSON, not UTF-8, or nested without end
        return None


def _entry(u: HostUser) -> dict:
    conn = _gw.get_db()
    try:
        blocked = user_blocks.is_blocked(conn, u.key)
    finally:
        conn.close()
    return {"id": u.id, "user_key": u.key, "name": u.name, "email": u.email, "admin": u.admin,
            "groups": [{"id": gid, "name": name} for gid, name in u.groups],
            "blocked": blocked, "created_at": u.created_at, "updated_at": u.updated_at}


def _number(text: str | None, default: int | None, least: int) -> int | None:
    if text is None:
        return default
    if not re.fullmatch(r"[0-9]{1,9}", text) or int(text) < least:
        raise ValueError
    return int(text)


PAPER_ROUTES = ("/pdf", "/pdf/exists", "/enriched")
# For a PDF viewer that asks for parts of the file or has it already.
_PAPER_ASKS = ("Accept", "Range", "If-Range", "If-None-Match", "If-Modified-Since")
_PAPER_ANSWERS = ("accept-ranges", "content-range", "last-modified")


def register(app: FastAPI, gw, settings: Settings) -> None:
    """Call last: the layer added last is the outermost one."""
    global _gw
    _gw = gw
    app.add_middleware(HostLogin, settings=settings)
    host_page.register(app, settings)
    # The router would send "/assets" to "/assets/" on the gateway's own address,
    # which is not the one the browser knows.
    app.router.redirect_slashes = False
    if len(settings.tokens) > 1:
        log.warning("a second host secret is accepted (MUNIN_HOST_TOKEN_NEXT). Empty it when the change is done.")

    @app.put("/host/users/{user_id}")
    async def put_user(request: Request, user_id: str):
        if not ID_RE.fullmatch(user_id):
            return _err(400, "invalid_request", ID_RULE)
        try:
            entry = parse_entry(await _json(request))
        except ValueError as e:
            return _err(400, "invalid_request", str(e))
        try:
            _save(user_id, *entry)
            user = _find("id", user_id)
            log.info("host user %s registered: admin %s, %d group(s)", user.key, user.admin, len(user.groups))
            return _entry(user)
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)

    @app.get("/host/users/{user_id}")
    async def get_user(user_id: str):
        if not ID_RE.fullmatch(user_id):
            return _err(400, "invalid_request", ID_RULE)
        try:
            user = _find("id", user_id)
            return _entry(user) if user else _err(404, "unknown_user", f"This user has not been registered with {PRODUCT.name}.")
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)

    # A block may arrive before the user is registered. There is one state per
    # user: whoever changed it last wins, the host or an admin in the Users tab.
    @app.put("/host/users/{user_id}/block")
    async def block_user(request: Request, user_id: str):
        if not ID_RE.fullmatch(user_id):
            return _err(400, "invalid_request", ID_RULE)
        body = await _json(request) if await request.body() else {}
        if not isinstance(body, dict):
            return _err(400, "invalid_request", "Send a JSON object, or nothing.")
        try:
            _only(body, ("reason",), "The block")
        except ValueError as e:
            return _err(400, "invalid_request", str(e))
        return await user_blocks.change(f"h-{user_id}", True, body.get("reason"), "host")

    @app.delete("/host/users/{user_id}/block")
    async def unblock_user(user_id: str):
        if not ID_RE.fullmatch(user_id):
            return _err(400, "invalid_request", ID_RULE)
        return await user_blocks.change(f"h-{user_id}", False, None, "host")

    @app.get(CHECK_ROLE)
    async def check_role(email: str = ""):
        who = email.strip().lower()
        if not who:
            return JSONResponse({"error": "email query param required"}, status_code=400)
        try:
            u = find(who)
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)
        if u is None:
            return JSONResponse({"email": who, "role": None, "group": None, "allowed_kb_contribution": False},
                                status_code=404)
        return {"user": u.key, "email": u.email, "name": u.name, "role": u.role, "group": u.group,
                "groups": [{"key": f"hg-{gid}", "slug": f"hg-{gid}", "name": name} for gid, name in u.groups],
                "allowed_kb_contribution": False}

    @app.api_route("/auth/me", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def auth_me(request: Request):
        """Who am I, for the page, in munin-auth's form. Nothing of it can be changed here."""
        if request.method != "GET":
            return _err(404, "not_found", "Not found.")
        try:
            u = find(request.headers.get("X-Munin-User", ""))
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)
        if u is None:
            return _err(403, "unknown_user", f"This user has not been registered with {PRODUCT.name}.")
        return JSONResponse({"email": u.email or "", "login_email": u.email or "", "user": u.key, "name": u.name,
                             "full_name": u.name, "nickname": "", "avatar": ""}, headers={"Cache-Control": "no-store"})

    @app.get("/api/admin/host-users")
    async def host_users(request: Request):
        """Everybody the host has registered: ?q= searches name, address, key and groups; limit, offset."""
        if not api_access._admin(request):
            return api_access._forbidden()
        ask = request.query_params
        try:
            limit, offset = _number(ask.get("limit"), None, 1), _number(ask.get("offset"), 0, 0)
        except ValueError:
            return _err(400, "invalid_request", "limit must be a number from 1 and offset one from 0.")
        try:
            users = everybody()
        except (sqlite3.Error, OSError) as e:
            return _unreadable(e)
        q = ask.get("q", "").strip().casefold()
        if q:
            users = [u for u in users
                     if any(q in t.casefold() for t in (u["name"], u["email"] or "", u["key"], *u["groups"]))]
        return JSONResponse({"users": users[offset:][:limit], "total": len(users)},
                            headers={"Cache-Control": "no-store"})

    @app.get("/paper/{path:path}")
    async def paper(request: Request, path: str):
        """In Munin itself Caddy sends /paper to retrieval. Here it has to pass
        the block guard. A DOI may contain slashes, "%2F", "?" and "#"."""
        if gw.has_dot_segment(path):
            return gw.invalid_path()
        if not any(path.endswith(r) and len(path) > len(r) for r in PAPER_ROUTES):
            return _err(404, "not_found", "Not found.")
        caller = gw.browser_caller(request)
        if caller is None:
            return _err(401, "unauthorized", "Authentication required.")
        # As the browser sent it: decoded, a "%3F" in the DOI would start the query.
        url = request.scope["raw_path"].decode("latin-1")
        query = request.scope.get("query_string", b"").decode("latin-1")
        url = (url + (f"?{query}" if query else "")).replace("#", "%23")
        headers = {"X-Munin-User": gw.header_safe(caller.key), "X-Munin-Email": gw.header_safe(caller.email),
                   "X-Munin-Name": gw.header_safe(caller.name), "X-Munin-Auth-Source": "browser"}
        headers.update({k: gw.header_safe(request.headers[k]) for k in _PAPER_ASKS if k in request.headers})
        try:
            # Never the standby: only the main server has the papers.
            upstream = gw.http_client.build_request("GET", url, headers=headers)
            return await gw.stream_download(gw.http_client, upstream, _PAPER_ANSWERS)
        except httpx.InvalidURL:
            return gw.invalid_path()
        except httpx.HTTPError as e:
            log.warning("paper: the backend did not answer: %s", type(e).__name__)
            return _err(502, "proxy_error", "Backend unavailable.")
