"""Blocking a user: refusal on every route, open connections, and the two
copies in munin-auth and retrieval (user_blocks.py).

The targets are real HTTP servers on loopback that can go down, answer slowly
and come back, and the gateway runs under uvicorn where connections matter.
"""
import asyncio
import json
import logging
import re
import socket
import sqlite3
import time
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from starlette.routing import Route

ADMIN = {"X-Munin-User": "u1", "X-Munin-Email": "admin@example.org", "X-Munin-Role": "admin"}
USER = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org"}
RAW = "sk-munin-" + "ef" * 16
KEY = {"Authorization": f"Bearer {RAW}"}
BLOCKED = {"error": {"code": "user_blocked", "message": "Your access has been blocked by an admin."}}
AUTH_TOKEN, GATEWAY_TOKEN = "kb-token", "gateway-token"


# ── Fake servers ─────────────────────────────────────────────────────────────

class Server:
    """An ASGI app on a fixed loopback port; down() closes the port."""

    def __init__(self, app):
        self.app = app
        self.server = None
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    async def up(self):
        self.server = uvicorn.Server(uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_config=None, timeout_graceful_shutdown=1))
        self.server.install_signal_handlers = lambda: None
        self.task = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.01)
        return self

    async def down(self):
        if self.server:
            self.server.should_exit = True
            await self.task
            self.server = None


class Target:
    """munin-auth or retrieval: the internal routes, plus a few slow answers."""

    def __init__(self, header, value):
        self.header, self.value = header, value
        self.blocked: set[str] = set()
        self.puts: list[tuple[str, bool]] = []
        self.lists = 0
        self.paths: list[str] = []
        self.delays: list[float] = []   # one per PUT, before it takes effect
        self.status = 200
        self.garbage = None
        self.closed: list[str] = []     # streams the gateway hung up on
        self.uploaded = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                m = await receive()
                await send({"type": m["type"] + ".complete"})
                if m["type"] == "lifespan.shutdown":
                    return
        path, headers = scope["path"], {k.decode(): v.decode() for k, v in scope["headers"]}
        self.paths.append(path)

        async def answer(status, body):
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": json.dumps(body).encode()})

        if path.startswith("/internal/user-blocks"):
            if headers.get(self.header) != self.value or any(h.startswith("x-munin-user") for h in headers):
                return await answer(401, {})
            if self.status != 200:
                return await answer(self.status, {})
            if scope["method"] == "GET":
                self.lists += 1
                return await answer(200, self.garbage or {"blocked": sorted(self.blocked)})
            body = json.loads((await receive())["body"])
            key = path.rsplit("/", 1)[1]
            if "@" in key and self.header == "authorization":
                return await answer(400, {})        # munin-auth knows accounts only
            if self.delays:
                await asyncio.sleep(self.delays.pop(0))
            (self.blocked.add if body["blocked"] else self.blocked.discard)(key)
            self.puts.append((key, body["blocked"]))
            return await answer(200, {"user_key": key, "blocked": body["blocked"]})

        if path.endswith("/files/in/big.bin"):
            while True:
                m = await receive()
                if m["type"] == "http.disconnect":
                    self.closed.append(path)
                    return
                self.uploaded += len(m.get("body", b""))
                if not m.get("more_body"):
                    return await answer(200, {"size": self.uploaded})
        if path == "/api/chat/completions" or path.endswith(("/zip", "/file")) or path.startswith("/api/slow"):
            body = b""
            while True:
                m = await receive()
                body += m.get("body", b"")
                if not m.get("more_body"):
                    break
            wants = json.loads(body) if body else {}
            silent = path.startswith("/api/slow") or wants.get("silent")
            kind = b"text/event-stream" if wants.get("stream") else b"application/json"
            gone = asyncio.create_task(receive())
            if not silent:
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", kind)]})
                await send({"type": "http.response.body", "more_body": True, "body":
                            b'data: {"model": "m", "usage": {"prompt_tokens": 3, "completion_tokens": 4}}\n\n'})
            await gone      # never finishes by itself
            self.closed.append(path)
            return
        await answer(200, {"ok": True})


class World:
    def __init__(self, gw):
        self.gw = gw
        self.auth = Target("authorization", f"Bearer {AUTH_TOKEN}")
        self.cluster = Target("x-munin-gateway-token", GATEWAY_TOKEN)
        self.standby = Target("x-munin-gateway-token", GATEWAY_TOKEN)
        self.servers = {n: Server(getattr(self, n)) for n in ("auth", "cluster", "standby")}
        self.gateway = Server(gw.app)

    def row(self, key="u12"):
        conn = self.gw.get_db()
        try:
            return conn.execute("SELECT * FROM user_blocks WHERE user_key = ?", (key,)).fetchone()
        finally:
            conn.close()

    async def block(self, key="u12", blocked=True, **extra):
        r = await self.admin.put(f"/api/admin/user-blocks/{key}", json={"blocked": blocked, **extra})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def world(gw_env, monkeypatch):
    """`async with world() as w`: gateway and targets running."""
    @asynccontextmanager
    async def make(standby=False, sync=False, up=("auth", "cluster", "standby")):
        gw_env.init_db()
        w = World(gw_env)
        ub = gw_env.user_blocks
        monkeypatch.setattr(gw_env, "KB_GATE_TOKEN", AUTH_TOKEN)
        monkeypatch.setattr(gw_env, "AUTH_CHECK_URL", w.servers["auth"].url + "/admin/check-role")
        token = {"X-Munin-Gateway-Token": GATEWAY_TOKEN}
        clients = [httpx.AsyncClient(base_url=w.servers[n].url, headers=token) for n in ("cluster", "standby")]
        monkeypatch.setattr(gw_env, "http_client", clients[0])
        monkeypatch.setattr(gw_env, "standby_client", clients[1] if standby else None)
        monkeypatch.setattr(ub, "SYNC_INTERVAL_S", 0.1)
        monkeypatch.setattr(ub, "CONFIRM_WAIT_S", 1.0)
        monkeypatch.setenv("BACKEND_PROBE_DISABLED", "1")
        monkeypatch.setenv("USER_BLOCKS_SYNC_DISABLED", "0" if sync else "1")
        for n in up:
            await w.servers[n].up()
        await w.gateway.up()
        w.admin = httpx.AsyncClient(base_url=w.gateway.url, headers=ADMIN, timeout=10)
        w.user = httpx.AsyncClient(base_url=w.gateway.url, headers=USER, timeout=10)
        try:
            yield w
        finally:
            for t in getattr(gw_env.app.state, "user_blocks_sync", []):
                t.cancel()
            for c in (w.admin, w.user, *clients):
                await c.aclose()
            await w.gateway.down()
            for s in w.servers.values():
                await s.down()
    return make


async def until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


def add_key(gw, owner="u12", raw=RAW):
    conn = gw.get_db()
    conn.execute("INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) "
                 "VALUES (?, ?, ?, ?, 'k', '2026-12-01')", (f"key_{raw[-6:]}", gw.hash_key(raw), raw[:16], owner))
    conn.commit()
    conn.close()


def set_block(gw, key="u12", blocked=1):
    conn = gw.get_db()
    conn.execute("INSERT OR REPLACE INTO user_blocks (user_key, blocked, at) VALUES (?, ?, 'now')", (key, blocked))
    conn.commit()
    conn.close()


def usage(gw):
    conn = gw.get_db()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM usage_log")]
    finally:
        conn.close()


@pytest.fixture
def no_backend(gw_env, monkeypatch):
    """Requests that got through to the backend."""
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={"ok": True})

    async def ask_auth(owner):
        return httpx.Response(200, json={"email": "person@example.org", "role": "admin"})

    async def deliver(key, blocked):
        return []

    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url="http://cluster", transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(gw_env, "_ask_auth", ask_auth)
    monkeypatch.setattr(gw_env.user_blocks, "deliver", deliver)
    return seen


# ── Refusal ──────────────────────────────────────────────────────────────────

# Routes that do not look at who is calling. A new route is tested as refusing
# a blocked user unless it is added here.
PUBLIC = {"/health", "/api/system", "/munin-code/settings.json", "/munin-code/latest.json",
          "/munin-code/files/{version}/{name}",
          "/munin-code/redeem"}  # knows its user from the code: test_redeem below


def calls(app, public):
    for route in app.routes:
        assert isinstance(route, Route), f"decide about {route!r}"
        if (route.path in PUBLIC) is public:
            for method in sorted(route.methods - {"HEAD"}):
                yield method, re.sub(r"\{[^}]+\}", "x", route.path)


def test_every_route_refuses_a_blocked_user(client, gw_env, no_backend):
    add_key(gw_env)
    set_block(gw_env)
    todo = list(calls(gw_env.app, public=False))
    assert len(todo) > 40
    for method, path in todo:
        for headers in ({**USER, "X-Munin-Role": "admin"}, KEY, {**USER, "Authorization": "Bearer nonsense"}):
            r = client.request(method, path, headers=headers)
            assert (r.status_code, r.json()) == (403, BLOCKED), (method, path, headers)
    assert no_backend == []
    conn = gw_env.get_db()
    assert conn.execute("SELECT COUNT(*) FROM user_activity").fetchone()[0] == 0
    conn.close()


def test_public_routes_stay_open_to_a_blocked_user(client, gw_env, no_backend):
    set_block(gw_env)
    for method, path in calls(gw_env.app, public=True):
        r = client.request(method, path, headers=USER)
        assert "user_blocked" not in r.text and r.status_code != 503, (method, path)


def test_state_not_readable_is_503_for_every_route(client, gw_env, no_backend):
    add_key(gw_env)
    conn = gw_env.get_db()
    conn.execute("DROP TABLE user_blocks")
    conn.commit()
    conn.close()
    for method, path in calls(gw_env.app, public=False):
        for headers in ({**USER, "X-Munin-Role": "admin"}, KEY):
            r = client.request(method, path, headers=headers)
            assert r.status_code == 503 and r.json()["error"]["code"] == "block_state_unknown", (method, path)
    assert no_backend == []
    assert client.get("/health").status_code == 200


def test_database_that_cannot_be_opened_is_503(client, gw_env, no_backend, monkeypatch):
    def broken():
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(gw_env, "get_db", broken)
    r = client.get("/api/chats", headers=USER)
    assert r.status_code == 503 and r.json()["error"]["code"] == "block_state_unknown"
    assert no_backend == []


def test_other_users_and_strangers_are_untouched(client, gw_env, no_backend):
    set_block(gw_env)
    assert client.get("/api/chats", headers={**USER, "X-Munin-User": "u123"}).status_code == 200
    assert client.get("/api/chats").status_code == 401
    assert client.get("/api/chats", headers={"Authorization": "Bearer sk-munin-no"}).status_code == 401
    assert client.get("/api/tags").status_code == 200


@pytest.mark.parametrize("key", ["h-abc", "h-a.b_c", "u12"])
def test_any_form_of_user_key(client, gw_env, no_backend, key):
    who = {"X-Munin-User": key, "X-Munin-Email": "x@example.org"}
    assert client.put(f"/api/admin/user-blocks/{key}", headers=ADMIN, json={"blocked": True}).status_code == 200
    assert client.get("/api/chats", headers=who).json() == BLOCKED
    assert client.get("/api/chats", headers={**who, "X-Munin-User": key.upper()}).json() == BLOCKED
    assert client.put(f"/api/admin/user-blocks/{key}", headers=ADMIN, json={"blocked": False}).status_code == 200
    assert client.get("/api/chats", headers=who).status_code == 200


def test_an_api_key_kept_under_an_address_is_the_same_user(client, gw_env, no_backend):
    """Keys from before user keys name an address, not "u12"."""
    add_key(gw_env, owner="Person@example.org")
    assert client.get("/api/chats", headers=USER).status_code == 200   # links u12 to the address
    assert client.get("/v1/models", headers=KEY).status_code == 200
    set_block(gw_env)
    assert client.get("/v1/models", headers=KEY).json() == BLOCKED


def test_redeem_refuses_and_keeps_the_code(client, gw_env, no_backend):
    code = client.post("/api/munin-code/connect", headers=USER).json()["code"]
    body = {"code": code, "hostname": "h", "platform": "linux-x64"}
    set_block(gw_env)
    r = client.post("/munin-code/redeem", json=body)
    assert (r.status_code, r.json()) == (403, BLOCKED)
    conn = gw_env.get_db()
    assert conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0] == 0
    conn.execute("ALTER TABLE user_blocks RENAME TO hidden")
    conn.commit()
    assert client.post("/munin-code/redeem", json=body).json()["error"]["code"] == "block_state_unknown"
    conn.execute("ALTER TABLE hidden RENAME TO user_blocks")
    conn.commit()
    conn.close()
    set_block(gw_env, blocked=0)
    assert client.post("/munin-code/redeem", json=body).status_code == 200


# ── Admin routes ─────────────────────────────────────────────────────────────

def test_admin_block_list_unblock(client, gw_env, no_backend):
    r = client.put("/api/admin/user-blocks/u12", headers=ADMIN, json={"blocked": True, "reason": " left "})
    body = r.json()
    assert r.status_code == 200 and body.pop("at")
    assert body == {"user_key": "u12", "blocked": True, "reason": "left", "by": "admin@example.org",
                    "confirmed": True, "waiting": []}
    users = client.get("/api/admin/user-blocks", headers=ADMIN).json()["users"]
    assert set(users) == {"u12"} and set(users["u12"]) == {"blocked", "reason", "by", "at"}
    # Pressed again, by somebody else, without a reason: the first one stands.
    other = {**ADMIN, "X-Munin-User": "u2", "X-Munin-Email": "second@example.org"}
    again = client.put("/api/admin/user-blocks/u12", headers=other, json={"blocked": True}).json()
    assert (again["by"], again["reason"]) == ("admin@example.org", "left")
    client.put("/api/admin/user-blocks/u12", headers=ADMIN, json={"blocked": False})
    assert client.get("/api/admin/user-blocks", headers=ADMIN).json() == {"users": {}}


def test_admin_routes_are_for_browser_admins(client, gw_env, no_backend):
    add_key(gw_env, owner="u1")   # an admin's key, role admin according to munin-auth
    for headers in (USER, KEY, {}):
        assert client.get("/api/admin/user-blocks", headers=headers).status_code == 403
        r = client.put("/api/admin/user-blocks/u5", headers=headers, json={"blocked": True})
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert client.get("/api/admin/user-blocks", headers=ADMIN).json() == {"users": {}}


@pytest.mark.parametrize("key, body", [
    ("u12", {}), ("u12", {"blocked": "yes"}), ("u12", {"blocked": 1}), ("u12", []), ("u12", None),
    ("u12", {"blocked": True, "reason": 5}), ("u12", {"blocked": True, "reason": "x" * 501}),
    ("U12", {"blocked": True}), ("a@b.org", {"blocked": True}), ("%2e%2e", {"blocked": True}),
    ("u12%0a", {"blocked": True}),
])
def test_invalid_requests(client, gw_env, no_backend, key, body):
    r = client.put(f"/api/admin/user-blocks/{key}", headers=ADMIN,
                   content=b"not json" if body is None else json.dumps(body))
    assert r.status_code == 400 and r.json()["error"]["code"] in ("invalid_request", "invalid_path"), r.text
    assert client.get("/api/admin/user-blocks", headers=ADMIN).json() == {"users": {}}


def test_cannot_block_yourself(client, gw_env, no_backend):
    r = client.put("/api/admin/user-blocks/u1", headers=ADMIN, json={"blocked": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cannot_block_yourself"
    assert client.get("/api/admin/user-blocks", headers=ADMIN).status_code == 200


def test_the_internal_route_cannot_be_reached_through_the_gateway(client, gw_env, no_backend):
    add_key(gw_env)
    tries = ["/internal/user-blocks", "//internal/user-blocks", "/api/internal/user-blocks",
             "/api//internal/user-blocks", "/api/../internal/user-blocks", "/api/%2e%2e/internal/user-blocks",
             "/api/search/%2e%2e/internal/user-blocks", "/api/search/%252e%252e/internal/user-blocks",
             "/api/sources/..%2finternal/user-blocks", "/api/jobs/%2e%2e/%2e%2e/internal/user-blocks",
             "/v1/internal/user-blocks", "/v1/%2e%2e/internal/user-blocks", "/v1/../../internal/user-blocks"]
    for path in tries:
        for method in ("GET", "PUT", "POST"):
            for headers in (USER, ADMIN, KEY):
                client.request(method, path, headers=headers, json={"blocked": False})
    # What did go up stays below /api (retrieval's guard adds a second lock) or
    # below a root route whose name cannot turn into /internal.
    assert no_backend and all(p.startswith("/api/") for p in no_backend)
    assert not any(".." in httpx.URL("http://x" + p).path for p in no_backend)


def test_the_fallback_cannot_reach_the_internal_route(client, gw_env, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(404, json={})
    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url="http://cluster", transport=httpx.MockTransport(handler)))
    client.get("/api/sources", headers=USER)
    assert seen == ["/api/sources", "/sources"]   # the fallback is live
    for path in ("/api/internal/user-blocks", "/api//internal/user-blocks",
                 "/api/search/%2e%2e/internal/user-blocks", "/api/retrieve%2f..%2finternal/user-blocks"):
        client.get(path, headers=USER)
    assert not any(p.startswith(("/internal", "//internal")) for p in seen)


# ── Open connections ─────────────────────────────────────────────────────────

CHAT = {"model": "munin", "messages": [], "stream": True}


@pytest.mark.parametrize("path, headers", [("/api/chat/completions", USER), ("/v1/chat/completions", KEY)])
def test_block_ends_a_streamed_answer(world, gw_env, path, headers):
    async def run():
        async with world() as w:
            add_key(gw_env)
            async with httpx.AsyncClient(base_url=w.gateway.url, headers=headers) as c:
                async with c.stream("POST", path, json=CHAT) as r:
                    chunks = r.aiter_bytes()
                    assert b"usage" in await chunks.__anext__()
                    assert (await w.block())["confirmed"] is True
                    with pytest.raises(httpx.RemoteProtocolError):   # cut off, not ended
                        await asyncio.wait_for(chunks.__anext__(), 3)
            await until(lambda: w.cluster.closed == ["/api/chat/completions"])
            await until(lambda: usage(gw_env))
            rows = usage(gw_env)
            assert [(r["user_email"], r["tokens_input"], r["tokens_output"]) for r in rows] == [("u12", 3, 4)]
            assert not gw_env.user_blocks._running
    asyncio.run(run())


@pytest.mark.parametrize("path, headers, body", [
    ("/v1/chat/completions", KEY, {}),                  # headers came, the JSON did not
    ("/v1/chat/completions", KEY, {"silent": True}),    # nothing came yet
    ("/api/chat/completions", USER, {"silent": True}),
])
def test_block_ends_an_answer_that_has_not_started(world, gw_env, path, headers, body):
    async def run():
        async with world() as w:
            add_key(gw_env)
            async with httpx.AsyncClient(base_url=w.gateway.url, headers=headers) as c:
                asked = asyncio.create_task(c.post(path, json=body))
                await until(lambda: "/api/chat/completions" in w.cluster.paths)
                await asyncio.sleep(0.1)
                await w.block()
                r = await asyncio.wait_for(asked, 3)
            assert (r.status_code, r.json()) == (403, BLOCKED)
            await until(lambda: w.cluster.closed == ["/api/chat/completions"])
            assert [(x["user_email"], x["status_code"]) for x in usage(gw_env)] == [("u12", 403)]
    asyncio.run(run())


@pytest.mark.parametrize("path", ["/api/jobs/j1/zip", "/api/documents/d1/file"])
def test_block_ends_a_download(world, path):
    async def run():
        async with world() as w:
            async with w.user.stream("GET", path) as r:
                chunks = r.aiter_raw()
                await chunks.__anext__()
                await w.block()
                with pytest.raises(httpx.RemoteProtocolError):
                    await asyncio.wait_for(chunks.__anext__(), 3)
            await until(lambda: w.cluster.closed == [path])
    asyncio.run(run())


def test_block_ends_a_job_upload(world):
    async def run():
        async with world() as w:
            async def body():
                while True:
                    yield b"z" * 1000
                    await asyncio.sleep(0.02)
            up = asyncio.create_task(w.user.put("/api/jobs/j1/files/in/big.bin", content=body()))
            await until(lambda: w.cluster.uploaded > 3000)
            await w.block()
            try:
                assert (await asyncio.wait_for(up, 3)).json() == BLOCKED
            except httpx.HTTPError:
                pass   # the server may hang up before the client reads the answer
            await until(lambda: w.cluster.closed)
            sent = w.cluster.uploaded
            await asyncio.sleep(0.1)
            assert w.cluster.uploaded == sent
    asyncio.run(run())


def test_block_leaves_the_connections_of_others(world, gw_env):
    async def run():
        async with world() as w:
            other = {**USER, "X-Munin-User": "u13"}
            async with w.user.stream("POST", "/api/chat/completions", json=CHAT, headers=other) as r:
                chunks = r.aiter_bytes()
                await chunks.__anext__()
                await w.block()
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(chunks.__anext__(), 0.3)
                assert not w.cluster.closed and len(gw_env.user_blocks._running) == 1
            # The client leaving is still noticed, and recorded.
            await until(lambda: w.cluster.closed and usage(gw_env) and not gw_env.user_blocks._running)
    asyncio.run(run())


def test_usage_is_recorded_when_the_client_reads_nothing(gw_env):
    """Blocked while the relay waits for a slow client: the generator is
    suspended at its yield, where its own `finally` would not run."""
    ended = []

    class Upstream:
        status_code = 200

        async def aclose(self):
            ended.append("closed")

    async def body():
        yield b"x"

    async def run():
        stuck = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                stuck.set()
                await asyncio.Event().wait()

        async def receive():
            await asyncio.Event().wait()
        resp = gw_env.RelayResponse(body(), Upstream(), lambda: ended.append("logged"))
        task = asyncio.create_task(resp({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
        await stuck.wait()
        task.cancel()
        await asyncio.wait({task})
        assert ended == ["logged", "closed"]
    asyncio.run(run())


# ── Delivery ─────────────────────────────────────────────────────────────────

def test_block_and_unblock_reach_every_target(world):
    async def run():
        async with world(standby=True) as w:
            assert (await w.block())["confirmed"] is True
            for t in (w.auth, w.cluster, w.standby):
                assert t.blocked == {"u12"}
            assert (await w.block(blocked=False))["confirmed"] is True
            for t in (w.auth, w.cluster, w.standby):
                assert t.blocked == set() and t.puts == [("u12", True), ("u12", False)]
            assert (await w.user.get("/api/chats")).status_code == 200
    asyncio.run(run())


@pytest.mark.parametrize("name", ["auth", "cluster", "standby"])
def test_target_down_then_back(world, caplog, name):
    async def run():
        up = tuple(n for n in ("auth", "cluster", "standby") if n != name)
        async with world(standby=True, sync=True, up=up) as w:
            target = getattr(w, name)
            with caplog.at_level(logging.INFO, logger="api-gateway.user-blocks"):
                r = await w.block()
                assert r["confirmed"] is False and r["blocked"] is True
                assert r["waiting"] == [{"auth": "munin-auth", "cluster": "backend",
                                         "standby": "standby backend"}[name]]
                assert (await w.user.get("/api/chats")).json() == BLOCKED   # closed at once all the same
                for n in up:
                    assert getattr(w, n).blocked == {"u12"}
                await asyncio.sleep(0.5)                                     # several rounds
                assert target.blocked == set()
                await w.servers[name].up()
                await until(lambda: target.blocked == {"u12"})
                await until(lambda: "up to date again" in caplog.text)
                # Unblocked while it is away again.
                await w.servers[name].down()
                assert (await w.block(blocked=False))["confirmed"] is False
                await w.servers[name].up()
                await until(lambda: target.blocked == set())
                await until(lambda: caplog.text.count("up to date again") == 2)
            assert caplog.text.count("cannot be updated") == 2, caplog.text   # once per outage
    asyncio.run(run())


def test_slow_target_is_not_confirmed_but_gets_its_answer_through(world):
    async def run():
        async with world() as w:   # no loop: the push itself has to survive the wait
            w.cluster.delays = [1.6]
            began = time.monotonic()
            r = await w.block()
            assert r["confirmed"] is False and 0.9 < time.monotonic() - began < 1.5
            assert w.auth.blocked == {"u12"}
            await until(lambda: w.cluster.blocked == {"u12"})
            assert w.cluster.puts == [("u12", True)]
            # One that is still queued behind a slow one goes out too.
            w.cluster.delays = [1.6]
            first, second = await asyncio.gather(w.block("u13"), w.block("u14"))
            assert not first["confirmed"] and not second["confirmed"]
            await until(lambda: w.cluster.blocked == {"u12", "u13", "u14"})
    asyncio.run(run())


@pytest.mark.parametrize("sync", [False, True])
def test_retrieval_hears_of_the_address_an_old_key_works_under(world, gw_env, sync):
    """Its work runs there under the address, so the user key alone stops nothing."""
    async def run():
        async with world(standby=True, sync=sync) as w:
            add_key(gw_env, owner="Person@example.org")
            add_key(gw_env, owner="other@example.org", raw=RAW[:-2] + "aa")
            await w.user.get("/api/chats")                  # links u12 to the address
            assert (await w.block())["confirmed"] is True
            both = {"u12", "person@example.org"}
            assert w.auth.blocked == {"u12"} and w.cluster.blocked == w.standby.blocked == both
            n = len(w.cluster.puts)
            for target in gw_env.user_blocks.targets():
                await gw_env.user_blocks.reconcile(target)
            assert len(w.cluster.puts) == n and w.cluster.blocked == both, "both sides agree"
            w.cluster.blocked = set()                       # a restored backup
            await gw_env.user_blocks.reconcile(gw_env.user_blocks.targets()[1])
            assert w.cluster.blocked == both
            assert (await w.block(blocked=False))["confirmed"] is True
            assert w.auth.blocked == w.cluster.blocked == w.standby.blocked == set()
    asyncio.run(run())


def test_the_poll_does_not_fill_the_log(world, caplog):
    async def run():
        async with world(sync=True) as w:
            with caplog.at_level(logging.INFO):
                await w.block()
                n = w.cluster.lists
                await until(lambda: w.cluster.lists > n + 3)
                await w.user.get("/health")
            # Only httpx: the fake servers log their own requests here too.
            lines = " ".join(r.getMessage() for r in caplog.records if r.name == "httpx")
            assert "/internal/user-blocks" not in lines and "/health" in lines
    asyncio.run(run())


def test_a_later_state_is_never_overtaken(world):
    async def run():
        async with world() as w:
            w.cluster.delays = [0.5, 0.0]
            first = asyncio.create_task(w.block())
            await until(lambda: "/internal/user-blocks/u12" in w.cluster.paths)
            second = await w.block(blocked=False)
            await first
            assert second["confirmed"] is True
            assert w.cluster.puts == [("u12", True), ("u12", False)] and w.cluster.blocked == set()
    asyncio.run(run())


def test_startup_heals_both_ways(world, gw_env):
    async def run():
        gw_env.init_db()
        set_block(gw_env, "u12")
        set_block(gw_env, "u13", blocked=0)
        async with world(sync=True, up=("auth",)) as w:
            w.cluster.blocked = {"u13", "u99"}      # a restored backup
            await w.servers["cluster"].up()
            await until(lambda: w.cluster.blocked == {"u12"} and w.auth.blocked == {"u12"})
            n = len(w.cluster.puts)
            lists = w.cluster.lists
            await until(lambda: w.cluster.lists > lists + 2)
            assert len(w.cluster.puts) == n == 3    # nothing repeated once they agree
            w.cluster.blocked = set()               # restored again while running
            await until(lambda: w.cluster.blocked == {"u12"})
    asyncio.run(run())


def test_with_nobody_ever_blocked_the_loop_is_slow_but_runs(world, gw_env, monkeypatch):
    monkeypatch.setattr(gw_env.user_blocks, "IDLE_INTERVAL_S", 0.6)

    async def run():
        async with world(sync=True, up=("auth",)) as w:
            await w.servers["cluster"].up()
            w.cluster.blocked = {"u9"}
            await asyncio.sleep(0.3)
            assert w.auth.lists == 1
            await until(lambda: w.cluster.blocked == set())
            await w.block()     # the first block wakes it and sets the fast pace
            n = w.auth.lists
            await asyncio.sleep(0.45)
            assert w.auth.lists >= n + 2
    asyncio.run(run())


def test_unreadable_state_unblocks_nobody(world, gw_env):
    async def run():
        async with world() as w:
            w.cluster.blocked = {"u12"}
            conn = gw_env.get_db()
            conn.execute("DROP TABLE user_blocks")
            conn.commit()
            conn.close()
            ub = gw_env.user_blocks
            target = next(t for t in ub.targets() if t.name == "backend")
            await ub.reconcile(target)
            assert w.cluster.blocked == {"u12"} and w.cluster.puts == [] and target.ok is False
    asyncio.run(run())


@pytest.mark.parametrize("break_it", [
    lambda t: setattr(t, "status", 404), lambda t: setattr(t, "status", 500),
    lambda t: setattr(t, "value", "another token"),
])
def test_a_target_that_refuses_is_not_confirmed(world, break_it):
    async def run():
        async with world() as w:
            break_it(w.cluster)
            assert (await w.block())["confirmed"] is False
            assert w.auth.blocked == {"u12"}
    asyncio.run(run())


@pytest.mark.parametrize("answer", [{"blocked": None}, {"blocked": [1]}, {"users": []}, ["u12"]])
def test_a_malformed_list_changes_nothing(world, gw_env, answer):
    async def run():
        async with world() as w:
            set_block(gw_env)
            w.cluster.garbage = answer
            ub = gw_env.user_blocks
            target = next(t for t in ub.targets() if t.name == "backend")
            await ub.reconcile(target)
            assert w.cluster.puts == [] and target.ok is False
    asyncio.run(run())


def test_without_the_auth_token_it_is_never_confirmed(world, gw_env, monkeypatch):
    async def run():
        async with world() as w:
            monkeypatch.setattr(gw_env, "KB_GATE_TOKEN", "")
            assert (await w.block())["confirmed"] is False
            assert w.auth.paths == [] and w.cluster.blocked == {"u12"}
    asyncio.run(run())


@pytest.mark.parametrize("url, base", [
    ("http://127.0.0.1:8090/admin/check-role", "http://127.0.0.1:8090"),
    ("http://auth:80/admin/check-role", "http://auth"),
    ("https://host.example/auth/admin/check-role", "https://host.example/auth"),
    ("http://auth:8090/elsewhere", "http://auth:8090"),
])
def test_auth_base(gw_env, url, base):
    assert gw_env.user_blocks.auth_base(url) == base


def test_the_image_contains_every_module():
    """The Dockerfile names each file; a forgotten one breaks only the image."""
    from pathlib import Path
    here = Path(__file__).resolve().parent.parent
    copied = (here / "Dockerfile").read_text()
    assert [p.name for p in here.glob("*.py") if p.name not in copied] == []
