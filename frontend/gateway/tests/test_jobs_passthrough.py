"""/api/jobs* and /api/admin/jobs* through the gateway (docs/MUNIN-JOBS-INTERFACES.md §6).

Browser sessions only (an API key gets 403 jobs_browser_only), always the
cluster (never the standby), outside the token quota and usage_log, uploads
streamed and capped at 2 GiB by Content-Length, downloads streamed with the
result headers, 503 jobs_unavailable when the cluster is not reachable.
"""
import asyncio

import httpx
import pytest

USER = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org", "X-Munin-Name": "Person"}
JID = "j3f9a0c1b2d4e"


def _add_key(gw_env, owner: str) -> str:
    raw = "sk-munin-" + "cd" * 16
    conn = gw_env.get_db()
    conn.execute(
        "INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("key_jobs", gw_env.hash_key(raw), raw[:16], owner, "t", "2026-12-21T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()
    return raw


class Upstream:
    """The cluster: records requests, answers 200 JSON unless told otherwise."""

    def __init__(self):
        self.calls: list[dict] = []
        self.reply: httpx.Response | None = None
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("tunnel down", request=request)
        self.calls.append({"method": request.method, "path": request.url.raw_path.decode(),
                           "headers": dict(request.headers), "body": request.content})
        return self.reply or httpx.Response(200, json={"ok": True})


class UnreadTransport(httpx.AsyncBaseTransport):
    """httpx.MockTransport, but the response is left unread as a real
    transport leaves it, so stream_download can stream it."""

    def __init__(self, handler):
        self.handler = handler

    async def handle_async_request(self, request):
        await request.aread()
        resp = self.handler(request)
        return httpx.Response(resp.status_code, headers=resp.headers,
                              stream=httpx.ByteStream(resp.content))


@pytest.fixture
def upstream(gw_env, monkeypatch):
    up = Upstream()
    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url=gw_env.CLUSTER_TUNNEL, transport=UnreadTransport(up)))
    return up


def _usage_rows(gw_env) -> int:
    conn = gw_env.get_db()
    n = conn.execute("SELECT COUNT(*) FROM usage_log").fetchone()[0]
    conn.close()
    return n


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/jobs/options"),
    ("GET", "/api/jobs?state=active"),
    ("POST", "/api/jobs"),
    ("POST", f"/api/jobs/{JID}/submit"),
    ("DELETE", f"/api/jobs/{JID}"),
    ("GET", "/api/admin/jobs/status"),
    ("PUT", "/api/admin/jobs/users/u12"),
])
def test_browser_calls_pass_through_with_identity(client, gw_env, upstream, method, path):
    resp = client.request(method, path, headers={**USER, "Content-Type": "application/json"},
                          content=b'{"name": "x"}' if method in ("POST", "PUT") else None)
    assert resp.status_code == 200, resp.text
    call = upstream.calls[-1]
    assert call["method"] == method and call["path"] == path
    assert call["headers"]["x-munin-user"] == "u12"
    assert call["headers"]["x-munin-email"] == "person@example.org"
    assert call["headers"]["x-munin-name"] == "Person"


def test_api_key_is_refused(client, gw_env, upstream):
    raw = _add_key(gw_env, "u12")
    for path in ("/api/jobs/options", f"/api/jobs/{JID}/files/in/a.py", "/api/admin/jobs/status"):
        method = "PUT" if "/files/in/" in path else "GET"
        resp = client.request(method, path, headers={"Authorization": f"Bearer {raw}"},
                              content=b"x" if method == "PUT" else None)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "jobs_browser_only"
    assert upstream.calls == []


def test_unauthenticated_is_401(client, upstream):
    resp = client.get("/api/jobs/options")
    assert resp.status_code == 401 and upstream.calls == []


def test_no_quota_check_and_no_usage_log(client, gw_env, upstream, monkeypatch):
    monkeypatch.setattr(gw_env, "check_rate_limits",
                        lambda caller: pytest.fail("jobs must not touch the token quota"))
    client.post("/api/jobs", headers=USER, json={"name": "x"})
    client.post(f"/api/jobs/{JID}/submit", headers=USER, json={})
    client.put(f"/api/jobs/{JID}/files/in/a.py", headers=USER, content=b"print(1)")
    assert len(upstream.calls) == 3
    assert _usage_rows(gw_env) == 0


def test_activity_is_tracked(client, gw_env, upstream):
    client.get("/api/jobs/options", headers=USER)
    conn = gw_env.get_db()
    row = conn.execute("SELECT email, source FROM user_activity").fetchone()
    conn.close()
    assert tuple(row) == ("u12", "browser")


def test_always_the_cluster_never_the_standby(client, gw_env, upstream, monkeypatch):
    def standby(_request):
        raise AssertionError("jobs went to the standby")
    monkeypatch.setattr(gw_env, "standby_client", httpx.AsyncClient(
        base_url="http://standby", transport=httpx.MockTransport(standby)))
    monkeypatch.setattr(gw_env.backend_state, "use_standby", lambda: True)
    resp = client.get("/api/jobs/options", headers=USER)
    assert resp.status_code == 200 and len(upstream.calls) == 1


def test_cluster_down_is_503_jobs_unavailable(client, upstream):
    upstream.down = True
    for method, path in (("GET", "/api/jobs/options"), ("PUT", f"/api/jobs/{JID}/files/in/a.py"),
                         ("GET", f"/api/jobs/{JID}/zip")):
        resp = client.request(method, path, headers=USER, content=b"x" if method == "PUT" else None)
        assert resp.status_code == 503, (method, path)
        assert resp.json()["error"]["code"] == "jobs_unavailable"


def test_status_and_error_body_pass_through(client, upstream):
    body = {"error": {"code": "limit_active", "limit": 2, "message": "You already have 2 jobs."}}
    upstream.reply = httpx.Response(409, json=body)
    resp = client.post(f"/api/jobs/{JID}/submit", headers=USER, json={})
    assert resp.status_code == 409 and resp.json() == body
    upstream.reply = httpx.Response(204)
    resp = client.delete(f"/api/jobs/{JID}", headers=USER)
    assert resp.status_code == 204 and resp.content == b""


def test_encoded_file_name_reaches_the_cluster_as_sent(client, upstream):
    client.get(f"/api/jobs/{JID}/files/work/a%3Fb%20c.csv", headers=USER)
    assert upstream.calls[-1]["path"] == f"/api/jobs/{JID}/files/work/a%3Fb%20c.csv"


def test_dot_segments_are_refused(client, upstream):
    resp = client.get(f"/api/jobs/{JID}/files/%2E%2E/%2E%2E/%2E%2E/chat/completions", headers=USER)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_path"
    assert upstream.calls == []


def test_upload_over_2gib_is_413_before_forwarding(client, gw_env, upstream):
    too_big = gw_env.JOBS_MAX_INPUT_BYTES + 1

    async def run():
        transport = httpx.ASGITransport(app=gw_env.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            async def body():
                yield b"x" * 10
            return await c.put(f"/api/jobs/{JID}/files/in/big.bin", content=body(),
                               headers={**USER, "Content-Length": str(too_big)})

    resp = asyncio.run(run())
    assert resp.status_code == 413
    err = resp.json()["error"]
    assert err["code"] == "input_too_large" and err["limit"] == 2147483648
    assert upstream.calls == []


class StreamingCluster(httpx.AsyncBaseTransport):
    """Reads the upload chunk by chunk (MockTransport reads it whole first)."""

    def __init__(self, events: list):
        self.events = events
        self.request: httpx.Request | None = None

    async def handle_async_request(self, request):
        self.request = request
        size = 0
        async for chunk in request.stream:
            size += len(chunk)
            self.events.append(("cluster", len(chunk)))
        return httpx.Response(200, json={"path": "in/big.bin", "size": size, "input_bytes": size})


def test_upload_is_streamed_not_buffered(gw_env, monkeypatch):
    gw_env.init_db()
    events: list = []
    cluster = StreamingCluster(events)
    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url=gw_env.CLUSTER_TUNNEL, transport=cluster))
    chunk, n = b"z" * 65536, 8

    async def body():
        for _ in range(n):
            events.append(("client", len(chunk)))
            yield chunk
            await asyncio.sleep(0)

    async def run():
        transport = httpx.ASGITransport(app=gw_env.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            return await c.put(f"/api/jobs/{JID}/files/in/big.bin?offset=0", content=body(),
                               headers={**USER, "Content-Type": "application/octet-stream",
                                        "Content-Length": str(len(chunk) * n)})

    resp = asyncio.run(run())
    assert resp.status_code == 200, resp.text
    assert resp.json()["size"] == len(chunk) * n
    req = cluster.request
    assert req.url.raw_path.decode() == f"/api/jobs/{JID}/files/in/big.bin?offset=0"
    assert req.headers["content-length"] == str(len(chunk) * n)
    assert "transfer-encoding" not in req.headers
    assert req.headers["x-munin-user"] == "u12"
    first_cluster = next(i for i, e in enumerate(events) if e[0] == "cluster")
    last_client = max(i for i, e in enumerate(events) if e[0] == "client")
    assert first_cluster < last_client, events
    assert _usage_rows(gw_env) == 0


def test_download_streams_with_result_headers(gw_env, monkeypatch):
    gw_env.init_db()
    payload = b"PK" + b"\0" * (2 * 1024 * 1024)

    class Cluster(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            assert request.url.path == f"/api/jobs/{JID}/zip"
            return httpx.Response(200, stream=httpx.ByteStream(payload), headers={
                "content-type": "application/zip",
                "content-disposition": f'attachment; filename="fit-{JID}.zip"',
                "x-content-type-options": "nosniff", "content-security-policy": "sandbox",
                "x-internal": "dropped"})

    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url=gw_env.CLUSTER_TUNNEL, transport=Cluster()))
    from fastapi.testclient import TestClient
    with TestClient(gw_env.app) as c:
        with c.stream("GET", f"/api/jobs/{JID}/zip?area=results", headers=USER) as resp:
            got = b"".join(resp.iter_raw())
            headers = resp.headers
    assert resp.status_code == 200 and got == payload
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == "sandbox"
    assert headers["content-disposition"] == f'attachment; filename="fit-{JID}.zip"'
    assert "x-internal" not in headers


def test_download_paths_use_stream_download(client, gw_env, upstream, monkeypatch):
    used: list[str] = []

    async def fake_stream(_client, req):
        used.append(req.url.path)
        from fastapi.responses import Response
        return Response(b"ok")
    monkeypatch.setattr(gw_env, "stream_download", fake_stream)
    client.get(f"/api/jobs/{JID}/files/work/a.csv", headers=USER)
    client.get(f"/api/jobs/{JID}/zip", headers=USER)
    client.get(f"/api/jobs/{JID}/files", headers=USER)        # JSON listing
    client.get(f"/api/jobs/{JID}/log", headers=USER)
    assert used == [f"/api/jobs/{JID}/files/work/a.csv", f"/api/jobs/{JID}/zip"]
    assert len(upstream.calls) == 2


def test_other_api_paths_still_use_the_catch_all(client, gw_env, upstream):
    """/api/jobsfoo and /api/admin/jobsx are not jobs routes."""
    client.get("/api/jobsfoo", headers=USER)
    assert upstream.calls[-1]["path"] == "/api/jobsfoo"
    assert _usage_rows(gw_env) == 1


@pytest.mark.parametrize("path", [
    "/api/x/%2e%2e/jobs/options",
    "/api/x/%2E%2E/admin/jobs/status",
    "/api/chats/%2e/%2e%2e/jobs",
    "/api/personas/%2e%2e/jobs/options",
])
def test_catch_all_refuses_dot_segments(client, gw_env, upstream, path):
    """A dot segment in the catch-all would be resolved by httpx on the way
    up, so an API key could reach /api/jobs past jobs_browser_only."""
    raw = _add_key(gw_env, "u12")
    for headers in ({"Authorization": f"Bearer {raw}"}, USER, {}):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 400, (path, resp.status_code)
        assert resp.json()["error"]["code"] == "invalid_path"
    assert upstream.calls == []



@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/%2e%2e/deepresearch/queue"),
    ("POST", "/v1/%2E%2E/mcp/call"),
    ("POST", "/v1/chat/%2e%2e/%2e%2e/mcp/call"),
    ("GET", "/v1/x/%2e%2e/jobs/options"),
    ("GET", "/v1/%2e/models"),
])
def test_v1_refuses_dot_segments(client, gw_env, upstream, method, path):
    raw = _add_key(gw_env, "u12")
    for headers in ({"Authorization": f"Bearer {raw}"}, USER, {}):
        resp = client.request(method, path, headers=headers)
        assert resp.status_code == 400, (path, resp.status_code)
        assert resp.json()["error"]["code"] == "invalid_path"
    assert upstream.calls == []


@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/jobs"), ("POST", "/v1/jobs"), ("GET", "/v1/jobs/options"), ("GET", "/v1/admin/jobs/status"),
])
def test_v1_does_not_reach_the_jobs(client, gw_env, upstream, method, path):
    """Jobs are for the browser only, whichever address an API key uses."""
    raw = _add_key(gw_env, "u12")
    resp = client.request(method, path, headers={"Authorization": f"Bearer {raw}"})
    assert resp.status_code == 403, (path, resp.status_code)
    assert upstream.calls == []


@pytest.mark.parametrize("path, sent", [
    ("jobs%3Fx", "/api/jobs%3Fx"), ("admin/jobs%3Fx", "/api/admin/jobs%3Fx"), ("jobs%23x", "/api/jobs%23x"),
    # Decoded twice, these were /api/jobs, /api/jobs/options and /api/x/../jobs.
    ("%256Aobs", "/api/%256Aobs"), ("jobs%252Foptions", "/api/jobs%252Foptions"),
    ("x/%252e%252e/jobs", "/api/x/%252e%252e/jobs"),
])
def test_the_backend_reads_the_path_that_was_checked(client, gw_env, upstream, path, sent):
    """Sent on as decoded, each of these was another path for the backend, past
    jobs_browser_only."""
    key = {"Authorization": f"Bearer {_add_key(gw_env, 'u12')}"}

    async def ask():
        # Not the test client: it decodes a path twice itself.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw_env.app), base_url="http://t") as c:
            for prefix in ("/api/", "/v1/"):
                for query in ("", "?a=%2F&b=1"):
                    assert (await c.get(prefix + path + query, headers=key)).status_code == 200
                    assert upstream.calls[-1]["path"] == sent + query
    asyncio.run(ask())


def test_ordinary_paths_are_sent_as_before(client, upstream):
    for path in ("/api/chats/c1", "/api/artifacts/c1/a%20b%20(1).csv", "/api/sources/10.1/x:y;z@1,2",
                 "/api/artifacts/c1/%C3%A4%20%25.txt"):
        client.get(path + "?q=a%20b", headers=USER)
        assert upstream.calls[-1]["path"] == path + "?q=a%20b"


@pytest.mark.parametrize("path", ["/api/chats%00", "/v1/x%00", "/api/a%7Fb"])
def test_control_characters_are_refused(client, upstream, path):
    resp = client.get(path, headers=USER)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_path"
    assert upstream.calls == []


def test_a_resumed_answer_goes_on_where_it_was(client, upstream):
    """Without the header the backend repeats the answer from its first event."""
    path = "/api/chat/completions/resume?stream_id=s"
    client.get(path, headers={**USER, "Accept": "text/event-stream", "Last-Event-ID": "s-8"})
    assert upstream.calls[-1]["headers"]["last-event-id"] == "s-8"
    client.get(path, headers=USER)
    assert "last-event-id" not in upstream.calls[-1]["headers"]
