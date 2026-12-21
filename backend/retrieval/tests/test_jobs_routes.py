"""/api/jobs/* and /api/admin/jobs* forwarding (docs/MUNIN-JOBS-INTERFACES.md, section 5).

Retrieval maps the public routes to the job broker's routes on a unix socket,
sends the caller's own identity (never client headers), streams uploads and
downloads, refuses path parameters that could reach another broker route,
answers 503 jobs_unavailable when the broker is not there, and applies
JOBS_ENABLED. The broker is an httpx.MockTransport (or a small transport of
our own where MockTransport would read the body first); one test runs a real
broker app on a temporary unix socket. No main.py imports, no network.

    python -m pytest backend/retrieval/tests/test_jobs_routes.py
"""
from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jobs_admin_routes  # noqa: E402
import jobs_client  # noqa: E402
import jobs_routes  # noqa: E402
import metrics_proxy  # noqa: E402

ADMIN = {"X-Munin-User": "u1", "X-Munin-Email": "admin@example.org"}
USER = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org"}
OTHER = {"X-Munin-User": "u13", "X-Munin-Email": "other@example.org"}
JID = "j3f9a0c1b2d4e"
JOB = {"id": JID, "name": "fit spectra", "state": "draft"}


class FakeBroker:
    """The broker: records each request, answers from `replies` by
    (method, path), else 200 with a small JSON body."""

    def __init__(self):
        self.calls: list[dict] = []
        self.replies: dict[tuple[str, str], httpx.Response] = {}
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no socket", request=request)
        self.calls.append({
            "method": request.method,
            "path": request.url.raw_path.decode().split("?", 1)[0],
            "query": request.url.query.decode(),
            "headers": dict(request.headers),
            "body": request.content,
        })
        reply = self.replies.get((request.method, request.url.path))
        if reply is not None:
            return reply
        return httpx.Response(200, json={"ok": True, "path": request.url.path})

    @property
    def last(self) -> dict:
        return self.calls[-1]


class BrokerTransport(httpx.AsyncBaseTransport):
    """Like httpx.MockTransport, but the response is left unread, as a real
    transport leaves it (MockTransport reads it, and a streamed download
    could then not be streamed again)."""

    def __init__(self, handler):
        self.handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        resp = self.handler(request)
        return httpx.Response(resp.status_code, headers=resp.headers,
                              stream=httpx.ByteStream(resp.content))


@pytest.fixture
def broker(monkeypatch):
    fake = FakeBroker()
    monkeypatch.setattr(jobs_client, "_transport", BrokerTransport(fake))
    monkeypatch.setenv("JOBS_ENABLED", "all")
    monkeypatch.setattr(metrics_proxy, "is_configured", lambda: True)

    async def role(_client, email):
        return "admin" if email == ADMIN["X-Munin-Email"] else "user"
    monkeypatch.setattr(metrics_proxy, "lookup_role", role)
    return fake


async def _admin_stand_in(request: Request) -> str:
    """main._require_admin_email for a bare app: main.py itself is not
    imported here (Qdrant, Neo4j, vLLM). test_admin_router_mounted_behind_
    admin_check pins that main.py mounts the router behind the real one."""
    if not await jobs_client.is_admin(request):
        raise HTTPException(status_code=403, detail={"error": {"message": "Admin role required"}})
    return request.headers["X-Munin-Email"]


def make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(jobs_routes.router)
    app.include_router(jobs_admin_routes.router, dependencies=[Depends(_admin_stand_in)])
    return app


@pytest.fixture
def client(broker):
    with TestClient(make_app()) as c:
        yield c


def err(resp: httpx.Response) -> dict:
    body = resp.json()
    return body.get("error") or body["detail"]["error"]


# ── Path mapping and identity ───────────────────────────────────────────────

USER_ROUTES = [
    ("GET", "/api/jobs/options", "/jobs/options"),
    ("GET", "/api/jobs/cluster", "/jobs/cluster"),
    ("GET", "/api/jobs", "/jobs"),
    ("POST", "/api/jobs", "/jobs"),
    ("GET", f"/api/jobs/{JID}", f"/jobs/{JID}"),
    ("PATCH", f"/api/jobs/{JID}", f"/jobs/{JID}"),
    ("DELETE", f"/api/jobs/{JID}", f"/jobs/{JID}"),
    ("DELETE", f"/api/jobs/{JID}/files/in/data/a.csv", f"/jobs/{JID}/files/in/data/a.csv"),
    ("GET", f"/api/jobs/{JID}/files", f"/jobs/{JID}/files"),
    ("GET", f"/api/jobs/{JID}/log", f"/jobs/{JID}/log"),
    ("POST", f"/api/jobs/{JID}/submit", f"/jobs/{JID}/submit"),
    ("POST", f"/api/jobs/{JID}/cancel", f"/jobs/{JID}/cancel"),
    ("POST", f"/api/jobs/{JID}/rerun", f"/jobs/{JID}/rerun"),
    ("PUT", f"/api/jobs/{JID}/files/in/fit.py", f"/jobs/{JID}/files/in/fit.py"),
    ("GET", f"/api/jobs/{JID}/files/work/result.csv", f"/jobs/{JID}/files/work/result.csv"),
    ("GET", f"/api/jobs/{JID}/zip", f"/jobs/{JID}/zip"),
]


@pytest.mark.parametrize("method,public,internal", USER_ROUTES)
def test_user_route_maps_to_broker_with_callers_identity(client, broker, method, public, internal):
    spoof = {"X-Munin-Admin-Email": "admin@example.org", "X-Forwarded-For": "10.0.0.9",
             "Cookie": "session=abc", "Authorization": "Bearer x"}
    body = b'{"name": "x"}' if method in ("POST", "PATCH", "PUT") else None
    resp = client.request(method, public, headers={**USER, **spoof}, content=body)
    assert resp.status_code == 200, resp.text
    call = broker.last
    assert (call["method"], call["path"]) == (method, internal)
    assert call["headers"]["x-munin-user"] == "u12"
    assert call["headers"]["x-munin-email"] == "person@example.org"
    for name in ("x-munin-admin-email", "x-forwarded-for", "cookie", "authorization"):
        assert name not in call["headers"], name
    if body is not None:
        assert call["body"] == body


def test_each_caller_sends_only_their_own_key(client, broker):
    client.get(f"/api/jobs/{JID}", headers=USER)
    client.get(f"/api/jobs/{JID}", headers=OTHER)
    assert [c["headers"]["x-munin-user"] for c in broker.calls] == ["u12", "u13"]


def test_query_string_is_forwarded(client, broker):
    client.get(f"/api/jobs/{JID}/log?from=5120&max=100", headers=USER)
    assert broker.last["query"] == "from=5120&max=100"
    client.get("/api/jobs?state=active&limit=10&before=j000000000001", headers=USER)
    assert broker.last["query"] == "state=active&limit=10&before=j000000000001"


def test_file_names_are_quoted_per_segment(client, broker):
    client.get(f"/api/jobs/{JID}/files/work/my%20plot.png", headers=USER)
    assert broker.last["path"] == f"/jobs/{JID}/files/work/my%20plot.png"


# ── Broker answers pass through unchanged ───────────────────────────────────

def test_broker_status_and_body_pass_through(client, broker):
    limit = {"error": {"code": "limit_active", "limit": 2,
                       "message": "You already have 2 jobs queued or running."}}
    broker.replies[("POST", f"/jobs/{JID}/submit")] = httpx.Response(409, json=limit)
    resp = client.post(f"/api/jobs/{JID}/submit", headers=USER, json={})
    assert resp.status_code == 409
    assert resp.json() == limit

    broker.replies[("POST", "/jobs")] = httpx.Response(201, json=JOB)
    resp = client.post("/api/jobs", headers=USER, json={"name": "fit spectra"})
    assert resp.status_code == 201 and resp.json() == JOB
    assert json.loads(broker.last["body"]) == {"name": "fit spectra"}
    assert broker.last["headers"]["content-type"] == "application/json"


def test_draft_delete_is_204_without_body(client, broker):
    broker.replies[("DELETE", f"/jobs/{JID}")] = httpx.Response(204)
    resp = client.delete(f"/api/jobs/{JID}", headers=USER)
    assert resp.status_code == 204 and resp.content == b""


def test_broker_5xx_is_passed_through(client, broker):
    broker.replies[("GET", f"/jobs/{JID}")] = httpx.Response(
        500, json={"error": {"code": "internal_error", "message": "Something went wrong."}})
    resp = client.get(f"/api/jobs/{JID}", headers=USER)
    assert resp.status_code == 500 and err(resp)["code"] == "internal_error"


def test_large_json_body_is_refused(client, broker):
    resp = client.post("/api/jobs", headers=USER, content=b"x" * (1024 * 1024 + 1))
    assert resp.status_code == 400 and err(resp)["code"] == "invalid_request"
    assert broker.calls == []


# ── Path parameters that could reach another broker route ───────────────────

@pytest.mark.parametrize("path", [
    "/api/jobs/options2",
    "/api/jobs/J3F9A0C1B2D4E",
    "/api/jobs/j3f9a0c1b2d4",
])
def test_malformed_job_id_is_404_and_not_forwarded(client, broker, path):
    resp = client.get(path, headers=USER)
    assert resp.status_code == 404 and err(resp)["code"] == "job_not_found"
    assert broker.calls == []


@pytest.mark.parametrize("method,path", [
    ("PUT", f"/api/jobs/{JID}/files/in/..%2F..%2F..%2Fadmin%2Fjobs%2Fsettings"),
    ("PUT", f"/api/jobs/{JID}/files/in/.hidden"),
    ("PUT", f"/api/jobs/{JID}/files/in/a%3Fb"),
    ("PUT", f"/api/jobs/{JID}/files/in/-rf"),
    ("PUT", f"/api/jobs/{JID}/files/in/" + "/".join(["d"] * 9)),
    ("PUT", f"/api/jobs/{JID}/files/in/" + "a" * 129),
    ("DELETE", f"/api/jobs/{JID}/files/in/a%2F..%2F..%2Fb"),
    ("GET", f"/api/jobs/{JID}/files/etc/passwd"),
    ("GET", f"/api/jobs/{JID}/files/work/..%2F..%2F..%2Fadmin%2Fjobs"),
    ("GET", f"/api/jobs/{JID}/files/out"),
])
def test_bad_file_path_is_400_and_not_forwarded(client, broker, method, path):
    resp = client.request(method, path, headers=USER, content=b"x" if method == "PUT" else None)
    assert resp.status_code == 400 and err(resp)["code"] == "invalid_path"
    assert broker.calls == []


# ── Uploads stream ──────────────────────────────────────────────────────────

class StreamingBroker(httpx.AsyncBaseTransport):
    """Reads the request body chunk by chunk (MockTransport would read it
    whole first) and notes when each chunk arrived."""

    def __init__(self, events: list):
        self.events = events
        self.headers: dict = {}
        self.path = ""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.headers = dict(request.headers)
        self.path = request.url.path
        size = 0
        async for chunk in request.stream:
            size += len(chunk)
            self.events.append(("broker", len(chunk)))
        return httpx.Response(200, json={"path": "in/big.bin", "size": size, "input_bytes": size})


def test_upload_body_is_streamed_not_buffered(broker, monkeypatch):
    events: list = []
    fake = StreamingBroker(events)
    monkeypatch.setattr(jobs_client, "_transport", fake)
    chunk = b"z" * 65536
    n = 8

    async def body():
        for _ in range(n):
            events.append(("client", len(chunk)))
            yield chunk
            await asyncio.sleep(0)

    async def run():
        transport = httpx.ASGITransport(app=make_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://retrieval") as c:
            return await c.put(f"/api/jobs/{JID}/files/in/big.bin?offset=0", content=body(),
                               headers={**USER, "Content-Type": "application/octet-stream",
                                        "Content-Length": str(len(chunk) * n)})

    resp = asyncio.run(run())
    assert resp.status_code == 200, resp.text
    assert resp.json()["size"] == len(chunk) * n
    assert fake.path == f"/jobs/{JID}/files/in/big.bin"
    assert fake.headers["content-length"] == str(len(chunk) * n)
    assert fake.headers["content-type"] == "application/octet-stream"
    assert fake.headers["x-munin-user"] == "u12"
    # Buffered, every client chunk would come before the first broker chunk.
    first_broker = next(i for i, e in enumerate(events) if e[0] == "broker")
    last_client = max(i for i, e in enumerate(events) if e[0] == "client")
    assert first_broker < last_client, events
    assert sum(1 for e in events if e[0] == "broker") > 1


def test_upload_offset_mismatch_passes_through(client, broker):
    broker.replies[("PUT", f"/jobs/{JID}/files/in/a.csv")] = httpx.Response(
        409, json={"error": {"code": "offset_mismatch", "size": 100, "message": "Resume at 100."}})
    resp = client.put(f"/api/jobs/{JID}/files/in/a.csv?offset=50", headers=USER, content=b"abc")
    assert resp.status_code == 409 and resp.json()["error"]["size"] == 100
    assert broker.last["query"] == "offset=50"


# ── Downloads stream ────────────────────────────────────────────────────────

class DownloadBroker(httpx.AsyncBaseTransport):
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self.body, self.status, self.headers = body, status, headers or {}
        self.closed = False

    async def handle_async_request(self, request):
        return httpx.Response(self.status, stream=httpx.ByteStream(self.body), headers=self.headers)


def test_download_streams_with_its_headers(broker, monkeypatch):
    body = b"x,y\n" + b"1,2\n" * 300_000
    fake = DownloadBroker(body, headers={
        "content-type": "text/csv", "content-length": str(len(body)),
        "content-disposition": 'attachment; filename="table.csv"',
        "x-content-type-options": "nosniff", "content-security-policy": "sandbox",
        "x-internal": "dropped", "set-cookie": "a=b"})
    monkeypatch.setattr(jobs_client, "_transport", fake)
    with TestClient(make_app()) as c:
        with c.stream("GET", f"/api/jobs/{JID}/files/work/table.csv", headers=USER) as resp:
            got = b"".join(resp.iter_raw())
            headers = resp.headers
    assert resp.status_code == 200 and got == body
    assert headers["content-disposition"] == 'attachment; filename="table.csv"'
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == "sandbox"
    assert "x-internal" not in headers and "set-cookie" not in headers


def test_download_returns_a_streaming_response(broker, monkeypatch):
    monkeypatch.setattr(jobs_client, "_transport", DownloadBroker(b"PK" + b"\0" * 1000,
                                                                 headers={"content-type": "application/zip"}))

    async def run():
        from starlette.requests import Request as StarRequest
        scope = {"type": "http", "method": "GET", "path": f"/api/jobs/{JID}/zip",
                 "query_string": b"area=all", "headers": []}
        return await jobs_client.forward_download(StarRequest(scope), f"/jobs/{JID}/zip", {})

    from fastapi.responses import StreamingResponse
    assert isinstance(asyncio.run(run()), StreamingResponse)


def test_download_error_is_relayed_whole(broker, monkeypatch):
    expired = json.dumps({"error": {"code": "files_expired", "message": "Deleted."}}).encode()
    monkeypatch.setattr(jobs_client, "_transport", DownloadBroker(
        expired, status=409, headers={"content-type": "application/json"}))
    with TestClient(make_app()) as c:
        resp = c.get(f"/api/jobs/{JID}/zip?area=results", headers=USER)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "files_expired"


# ── Broker not reachable ────────────────────────────────────────────────────

def test_broker_down_is_503_jobs_unavailable(client, broker):
    broker.down = True
    for method, path in (("GET", "/api/jobs/options"), ("GET", "/api/jobs/cluster"),
                         ("PUT", f"/api/jobs/{JID}/files/in/a.py"),
                         ("GET", f"/api/jobs/{JID}/zip")):
        resp = client.request(method, path, headers=USER, content=b"x" if method == "PUT" else None)
        assert resp.status_code == 503, (method, path)
        assert err(resp)["code"] == "jobs_unavailable"


def test_missing_socket_is_503(broker, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs_client, "_transport", None)
    monkeypatch.setenv("MUNIN_JOBS_SOCKET", str(tmp_path / "no-such.sock"))
    with TestClient(make_app()) as c:
        resp = c.get("/api/jobs/options", headers=USER)
    assert resp.status_code == 503
    assert err(resp) == {"code": "jobs_unavailable",
                         "message": "The job service is not reachable right now."}


def test_real_unix_socket_round_trip(broker, monkeypatch):
    """A broker app served by uvicorn on a temporary unix socket: JSON
    forwarding and a 3 MiB streamed upload go through the real transport."""
    uvicorn = pytest.importorskip("uvicorn")
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    seen: list = []

    async def options(request):
        seen.append(("options", request.headers.get("x-munin-user")))
        return JSONResponse({"images": [], "paused": False})

    async def upload(request):
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
        seen.append(("upload", request.path_params["path"], size))
        return JSONResponse({"path": "in/" + request.path_params["path"], "size": size,
                             "input_bytes": size})

    broker_app = Starlette(routes=[
        Route("/jobs/options", options),
        Route("/jobs/{jid}/files/in/{path:path}", upload, methods=["PUT"]),
    ])
    # AF_UNIX paths are short (108 bytes); pytest's tmp_path can be longer.
    sock_dir = tempfile.mkdtemp(prefix="mj-")
    sock = str(Path(sock_dir) / "broker.sock")
    server = uvicorn.Server(uvicorn.Config(broker_app, uds=sock, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        monkeypatch.setattr(jobs_client, "_transport", None)
        monkeypatch.setenv("MUNIN_JOBS_SOCKET", sock)
        payload = b"q" * (3 * 1024 * 1024)
        with TestClient(make_app()) as c:
            r1 = c.get("/api/jobs/options", headers=USER)
            r2 = c.put(f"/api/jobs/{JID}/files/in/data/big.bin", headers=USER, content=payload)
        assert r1.status_code == 200 and r1.json() == {"images": [], "paused": False}
        assert r2.status_code == 200 and r2.json()["size"] == len(payload)
        assert seen == [("options", "u12"), ("upload", "data/big.bin", len(payload))]
    finally:
        server.should_exit = True
        thread.join(timeout=5)


# ── Who may use jobs ────────────────────────────────────────────────────────

def test_no_user_key_is_401(client, broker):
    resp = client.get("/api/jobs/options")
    assert resp.status_code == 401 and err(resp)["code"] == "unauthorized"
    assert broker.calls == []


def test_jobs_enabled_admin_lets_only_admins_in(client, broker, monkeypatch):
    monkeypatch.setenv("JOBS_ENABLED", "admin")
    resp = client.get("/api/jobs/options", headers=USER)
    assert resp.status_code == 403 and err(resp)["code"] == "jobs_disabled"
    assert client.get("/api/jobs/options", headers=ADMIN).status_code == 200
    assert len(broker.calls) == 1


def test_jobs_enabled_default_is_admin(client, broker, monkeypatch):
    monkeypatch.delenv("JOBS_ENABLED", raising=False)
    assert client.get("/api/jobs/options", headers=USER).status_code == 403
    assert client.get("/api/jobs/options", headers=ADMIN).status_code == 200


@pytest.mark.parametrize("mode", ["off", "everyone"])
def test_jobs_enabled_off_or_unknown_lets_nobody_in(client, broker, monkeypatch, mode):
    monkeypatch.setenv("JOBS_ENABLED", mode)
    for who in (USER, ADMIN):
        resp = client.get("/api/jobs/options", headers=who)
        assert resp.status_code == 403 and err(resp)["code"] == "jobs_disabled"
    assert broker.calls == []


def test_failed_role_lookup_means_no(client, broker, monkeypatch):
    monkeypatch.setenv("JOBS_ENABLED", "admin")

    async def boom(_client, _email):
        raise httpx.ConnectError("auth down")
    monkeypatch.setattr(metrics_proxy, "lookup_role", boom)
    assert client.get("/api/jobs/options", headers=ADMIN).status_code == 403


# ── Admin routes ────────────────────────────────────────────────────────────

ADMIN_ROUTES = [
    ("GET", "/api/admin/jobs", "/admin/jobs"),
    ("GET", "/api/admin/jobs/status", "/admin/jobs/status"),
    ("GET", "/api/admin/jobs/settings", "/admin/jobs/settings"),
    ("PUT", "/api/admin/jobs/settings", "/admin/jobs/settings"),
    ("GET", "/api/admin/jobs/users", "/admin/jobs/users"),
    ("GET", "/api/admin/jobs/users/u12", "/admin/jobs/users/u12"),
    ("PUT", "/api/admin/jobs/users/u12", "/admin/jobs/users/u12"),
    ("POST", "/api/admin/jobs/pool/munin-job-009/release", "/admin/jobs/pool/munin-job-009/release"),
    ("POST", f"/api/admin/jobs/{JID}/cancel", f"/admin/jobs/{JID}/cancel"),
]


@pytest.mark.parametrize("method,public,internal", ADMIN_ROUTES)
def test_admin_route_maps_with_admin_email(client, broker, method, public, internal):
    body = b'{"paused": true}' if method in ("PUT", "POST") else None
    resp = client.request(method, public + "?state=active", headers=ADMIN, content=body)
    assert resp.status_code == 200, resp.text
    call = broker.last
    assert (call["method"], call["path"], call["query"]) == (method, internal, "state=active")
    assert call["headers"]["x-munin-admin-email"] == "admin@example.org"
    assert "x-munin-user" not in call["headers"]


@pytest.mark.parametrize("method,public,_internal", ADMIN_ROUTES)
def test_admin_routes_refuse_non_admins(client, broker, method, public, _internal):
    resp = client.request(method, public, headers=USER, content=b"{}" if method != "GET" else None)
    assert resp.status_code == 403
    assert broker.calls == []


def test_admin_routes_ignore_jobs_enabled(client, broker, monkeypatch):
    monkeypatch.setenv("JOBS_ENABLED", "off")
    assert client.get("/api/admin/jobs/status", headers=ADMIN).status_code == 200


@pytest.mark.parametrize("path,code", [
    ("/api/admin/jobs/users/u1..", 400),
    ("/api/admin/jobs/users/-u1", 400),
    # An encoded slash or a dot segment never matches a route at all.
    ("/api/admin/jobs/users/u1%2F..%2F..%2Fsettings", 404),
    ("/api/jobs/..%2Fadmin%2Fjobs", 404),
    ("/api/admin/jobs/pool/root/release", 400),
    ("/api/admin/jobs/pool/munin-job-1/release", 400),
    ("/api/admin/jobs/jnothex000000/cancel", 404),
])
def test_admin_path_params_are_checked(client, broker, path, code):
    method = "GET" if "/users/" in path else "POST"
    resp = client.request(method, path, headers=ADMIN)
    assert resp.status_code == code, resp.text
    assert broker.calls == []


def test_admin_router_mounted_behind_admin_check():
    """main.py mounts the admin router with _require_admin_email (the
    review_routes pattern) and the user router without it."""
    tree = ast.parse((Path(__file__).resolve().parent.parent / "main.py").read_text())
    mounts = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router" and node.args
                and isinstance(node.args[0], ast.Name)):
            mounts[node.args[0].id] = ast.unparse(node)
    assert "jobs_router" in mounts and "dependencies" not in mounts["jobs_router"]
    assert "_require_admin_email" in mounts["jobs_admin_router"]


def test_user_route_paths_cover_the_contract():
    """Every /api/jobs route of contract section 4 is on the router."""
    paths = {(m, r.path) for r in jobs_routes.router.routes for m in r.methods}
    for method, path in [
        ("GET", "/api/jobs/options"), ("GET", "/api/jobs/cluster"), ("POST", "/api/jobs"), ("GET", "/api/jobs"),
        ("GET", "/api/jobs/{job_id}"), ("PATCH", "/api/jobs/{job_id}"),
        ("DELETE", "/api/jobs/{job_id}"), ("PUT", "/api/jobs/{job_id}/files/in/{path:path}"),
        ("DELETE", "/api/jobs/{job_id}/files/in/{path:path}"),
        ("GET", "/api/jobs/{job_id}/files"), ("GET", "/api/jobs/{job_id}/files/{path:path}"),
        ("GET", "/api/jobs/{job_id}/zip"), ("POST", "/api/jobs/{job_id}/submit"),
        ("GET", "/api/jobs/{job_id}/log"), ("POST", "/api/jobs/{job_id}/cancel"),
        ("POST", "/api/jobs/{job_id}/rerun"),
    ]:
        assert (method, path) in paths, (method, path)


@pytest.mark.parametrize("name,quoted", [
    ("plot(1).png", "plot%281%29.png"),
    ("Ergebnis_\u00e4.csv", "Ergebnis_%C3%A4.csv"),
    (".hidden", ".hidden"),
    ("a?b #1.txt", "a%3Fb%20%231.txt"),
    ("50%.txt", "50%25.txt"),
    ("-rf", "-rf"),
])
def test_download_accepts_any_output_name_and_quotes_it(client, broker, name, quoted):
    """A job may write any name; downloads take any segment except '.',
    '..' and NUL (the broker checks again), quoted on the way."""
    from urllib.parse import quote
    resp = client.get(f"/api/jobs/{JID}/files/work/{quote(name, safe='')}", headers=USER)
    assert resp.status_code == 200, resp.text
    assert broker.calls[-1]["path"] == f"/jobs/{JID}/files/work/{quoted}"


@pytest.mark.parametrize("path", ["work/..%2Fin", "work/%2E%2E", "work/a%00b", "work/.", "in/" + "a" * 300])
def test_download_still_refuses_dot_segments_and_nul(client, broker, path):
    resp = client.get(f"/api/jobs/{JID}/files/{path}", headers=USER)
    assert resp.status_code == 400 and err(resp)["code"] == "invalid_path"
    assert broker.calls == []
