"""Requests for our own model only (own_model.py): the header, the switch of a key, and what the
gateway itself has to keep from a hosted model: the standby, and a retrieval that is too old."""
import sqlite3

import httpx
import pytest

import own_model

from .test_api_access import ADMIN, BEARER, BROWSER, RAW, USER

HEADER = "X-Munin-Own-Model-Only"
CHAT = {"model": "munin", "messages": [{"role": "user", "content": "hi"}]}
OTHER = {"X-Munin-User": "u8", "X-Munin-Email": "user8@example.org"}
ROUTES = ("/v1/chat/completions", "/api/chat/completions")


class Backend:
    """A retrieval. ``knows``: its /health says that it has heard of the header."""

    def __init__(self):
        self.got, self.up, self.knows, self.refuses = [], True, True, False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy", **({"own_model_only": True} if self.knows else {})})
        self.got.append(request)
        if self.refuses:
            return httpx.Response(503, headers={"x-should-retry": "false", "Retry-After": "7200"},
                                  json={"error": {"code": "own_model_unavailable", "message": "off"}})
        return httpx.Response(200, json={"ok": True, "choices": []})

    def marks(self) -> list:
        return [r.headers.get(HEADER) for r in self.got]


@pytest.fixture
def gw(client, gw_env, monkeypatch):
    conn = gw_env.get_db()
    conn.execute("INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                 ("key_u7", gw_env.hash_key(RAW), RAW[:16], USER, "laptop", "2026-12-01T00:00:00+00:00"))
    conn.commit()
    conn.close()

    async def ask_auth(owner):
        return httpx.Response(200, json={"email": "user7@example.org", "name": "User Seven", "role": "user"})
    monkeypatch.setattr(gw_env, "_ask_auth", ask_auth)
    gw_env.cluster, gw_env.standby = Backend(), Backend()
    for name, backend in (("http_client", gw_env.cluster), ("standby_client", gw_env.standby)):
        monkeypatch.setattr(gw_env, name, httpx.AsyncClient(base_url="http://b", transport=httpx.MockTransport(backend)))
    return gw_env


@pytest.fixture
def on_standby(gw, monkeypatch):
    """The cluster is off and the gateway has switched."""
    monkeypatch.setattr(gw, "backend_client", lambda *a, **k: gw.standby_client)
    gw.cluster.up = False


def switch(client, on, key="key_u7", headers=BROWSER):
    return client.patch(f"/api/keys/{key}", headers=headers, json={"own_model_only": on})


def refused(r, message):
    error = r.json()["error"]
    assert r.status_code == 503 and r.headers["x-should-retry"] == "false"
    assert (error["code"], error["type"], error["message"]) == ("own_model_unavailable", "service_unavailable", message)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("key, header, mark", [
    (False, None, None), (False, "0", None), (False, "false", None), (False, "1", "1"), (False, "True", "1"),
    (True, None, "1"), (True, "0", "1"), (True, "no", "1"), (True, "1", "1")])
def test_the_stricter_of_key_and_header_wins(client, gw, route, key, header, mark):
    if key:
        assert switch(client, True).json() == {"id": "key_u7", "own_model_only": True}
    r = client.post(route, headers={**BEARER, **({HEADER: header} if header is not None else {})}, json=CHAT)
    assert r.status_code == 200 and gw.cluster.marks() == [mark]


@pytest.mark.parametrize("route", ROUTES)
def test_the_header_sent_twice_or_wrong(client, gw, route):
    def post(*values):
        return client.post(route, json=CHAT, headers=[*BEARER.items(), *((HEADER, v) for v in values)])
    assert post("0", "1").status_code == 200 and post("1", "0").status_code == 200
    assert gw.cluster.marks() == ["1", "1"]
    for values in (["maybe"], ["1", "maybe"], ["2"]):
        r = post(*values)
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_header"
    assert len(gw.cluster.got) == 2


def test_a_browser_can_send_the_header_too(client, gw):
    client.post(ROUTES[1], headers={**BROWSER, HEADER: "1"}, json=CHAT)
    client.post(ROUTES[1], headers=BROWSER, json=CHAT)
    assert gw.cluster.marks() == ["1", None]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("stream", [True, False])
def test_nothing_goes_to_the_standby(client, gw, on_standby, route, stream):
    wish = {**BEARER, HEADER: "1"}
    refused(client.post(route, headers=wish, json={**CHAT, "stream": stream}), own_model.UNREACHABLE)
    switch(client, True)
    refused(client.post(route, headers=BEARER, json={**CHAT, "stream": stream}), own_model.UNREACHABLE)
    assert not gw.standby.got and not gw.cluster.got
    switch(client, False)
    assert client.post(route, headers=BEARER, json={**CHAT, "stream": stream}).status_code == 200
    assert gw.standby.marks() == [None]


def test_reading_still_works_on_the_standby(client, gw, on_standby):
    """No such route asks a model."""
    switch(client, True)
    assert client.get("/v1/models", headers=BEARER).status_code == 200
    assert client.get("/api/chats", headers={**BROWSER, HEADER: "1"}).status_code == 200


def test_the_moment_of_the_switch(client, gw, monkeypatch):
    """The cluster goes away and the gateway changes to the standby while the request is checked."""
    real = own_model.refusal

    async def then_switched(*a):
        answer = await real(*a)
        monkeypatch.setattr(gw, "backend_client", lambda *a, **k: gw.standby_client)
        gw.cluster.up = False
        return answer
    monkeypatch.setattr(own_model, "refusal", then_switched)
    r = client.post(ROUTES[0], headers={**BEARER, HEADER: "1"}, json=CHAT)
    refused(r, own_model.UNREACHABLE)
    assert not gw.standby.got


def test_a_retrieval_that_does_not_know_the_header_gets_nothing(client, gw):
    """Also the order of a split install: scripts/upgrade.sh begins with the gateway's machine."""
    gw.cluster.knows = False
    for route in ROUTES:
        refused(client.post(route, headers={**BEARER, HEADER: "1"}, json=CHAT), own_model.TOO_OLD)
    assert not gw.cluster.got
    assert client.post(ROUTES[0], headers=BEARER, json=CHAT).status_code == 200


def test_an_unreachable_backend_is_said_so(client, gw):
    gw.cluster.up = False
    refused(client.post(ROUTES[0], headers={**BEARER, HEADER: "1"}, json=CHAT), own_model.UNREACHABLE)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("stream", [True, False])
def test_the_refusal_of_retrieval_arrives_whole(client, gw, route, stream):
    gw.cluster.refuses = True
    r = client.post(route, headers={**BEARER, HEADER: "1"}, json={**CHAT, "stream": stream})
    assert (r.status_code, r.headers["retry-after"], r.headers["x-should-retry"]) == (503, "7200", "false")
    assert r.json()["error"]["code"] == "own_model_unavailable"


@pytest.mark.parametrize("by", ["retrieval", "gateway"])
def test_munin_code_gets_a_status_that_it_does_not_repeat(client, gw, by):
    """Qwen Code 0.30.6 repeats every 503, whatever x-should-retry says."""
    gw.cluster.refuses, gw.cluster.up = by == "retrieval", by == "retrieval"
    qwen = {**BEARER, "User-Agent": "QwenCode/0.30.6 (linux; x64)"}
    for stream in (True, False):
        r = client.post(ROUTES[0], headers={**qwen, HEADER: "1"}, json={**CHAT, "stream": stream})
        assert r.status_code == 424 and r.json()["error"]["code"] == "own_model_unavailable"
    if by == "retrieval":       # every other 503 keeps its status
        assert client.post(ROUTES[0], headers=qwen, json=CHAT).status_code == 503


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("error, status", [(httpx.ConnectError, 503), (httpx.ReadError, 502), (httpx.ReadTimeout, 502)])
def test_a_backend_that_goes_away_after_it_was_asked(client, gw, monkeypatch, route, stream, error, status):
    def answer(request):
        if request.url.path == "/health":
            return gw.cluster(request)
        raise error("gone", request=request)
    monkeypatch.setattr(gw, "http_client", httpx.AsyncClient(base_url="http://b", transport=httpx.MockTransport(answer)))
    r = client.post(route, headers={**BEARER, HEADER: "1"}, json={**CHAT, "stream": stream})
    if status == 503:
        refused(r, own_model.UNREACHABLE)
    assert r.status_code == status and not gw.standby.got
    assert client.post(route, headers=BEARER, json=CHAT).status_code == 502, "as ever without the wish"


@pytest.mark.parametrize("by", ["retrieval", "gateway"])
@pytest.mark.parametrize("stream", [True, False])
def test_on_api_everybody_gets_the_503(client, gw, by, stream):
    gw.cluster.refuses, gw.cluster.up = by == "retrieval", by == "retrieval"
    r = client.post(ROUTES[1], json={**CHAT, "stream": stream},
                    headers={**BEARER, HEADER: "1", "User-Agent": "QwenCode/0.30.6 (linux; x64)"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "own_model_unavailable"


# ── the switch ───────────────────────────────────────────────────────────────

def test_a_new_key_has_it_off_unless_asked(client, gw):
    for body, want in (({"name": "a"}, False), ({"name": "b", "own_model_only": True}, True)):
        made = client.post("/api/keys", headers=BROWSER, json=body).json()
        assert made["own_model_only"] is want
        listed = {k["id"]: k for k in client.get("/api/keys", headers=BROWSER).json()["keys"]}
        assert listed[made["id"]]["own_model_only"] is want
        gw.cluster.got.clear()
        client.post(ROUTES[0], headers={"Authorization": f"Bearer {made['key']}"}, json=CHAT)
        assert gw.cluster.marks() == ["1" if want else None]


def test_it_works_from_the_next_request_on_and_for_this_key_only(client, gw):
    second = client.post("/api/keys", headers=BROWSER, json={"name": "second"}).json()["key"]
    for on, mark in ((True, "1"), (False, None), (True, "1")):
        gw.cluster.got.clear()
        switch(client, on)
        client.post(ROUTES[0], headers=BEARER, json=CHAT)
        client.post(ROUTES[0], headers={"Authorization": f"Bearer {second}"}, json=CHAT)
        assert gw.cluster.marks() == [mark, None]


def test_who_may_change_it(client, gw):
    assert switch(client, True, headers={}).status_code == 401
    assert switch(client, True, headers=BEARER).status_code == 401, "a key cannot loosen itself"
    assert switch(client, True, headers=OTHER).status_code == 404
    assert switch(client, True, key="key_none").status_code == 404
    for bad in ({}, {"own_model_only": "yes"}, {"own_model_only": 1}, {"own_model_only": None}):
        assert client.patch("/api/keys/key_u7", headers=BROWSER, json=bad).status_code == 422
    assert client.get("/api/keys", headers=BROWSER).json()["keys"][0]["own_model_only"] is False
    client.delete("/api/keys/key_u7", headers=BROWSER)
    assert switch(client, True).status_code == 404, "revoked"


def test_an_admin_sees_and_changes_it(client, gw):
    url = f"/api/admin/api-access/{USER}/keys/key_u7"
    for headers in (BROWSER, OTHER, BEARER):
        assert client.patch(url, headers=headers, json={"own_model_only": True}).status_code == 403
    assert client.patch(url.replace(USER, "u8"), headers=ADMIN, json={"own_model_only": True}).status_code == 404
    for _ in range(2):      # the second changes nothing and is not written down
        got = client.patch(url, headers=ADMIN, json={"own_model_only": True}).json()
        assert [(k["id"], k["own_model_only"]) for k in got["keys"]] == [("key_u7", True)] and got["active_keys"] == 1
        assert [(e["kind"], e["reason"], e["by"]) for e in got["ledger"]] == [
            ("own_model", f"{RAW[:16]}: on", "admin@example.org")]
    client.post(ROUTES[0], headers=BEARER, json=CHAT)
    assert gw.cluster.marks() == ["1"]


# ── the database ─────────────────────────────────────────────────────────────

def test_an_older_database_keeps_its_keys_and_an_older_gateway_can_use_it_again(gw_env):
    conn = sqlite3.connect(gw_env.DB_PATH)
    conn.executescript("""
        CREATE TABLE api_keys (id TEXT PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL, key_prefix TEXT NOT NULL,
            user_email TEXT NOT NULL, name TEXT, created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT);
        INSERT INTO api_keys VALUES ('k1', 'h1', 'sk-munin-1', 'u7', 'old', '2026', NULL, NULL);
        PRAGMA user_version = 3;""")
    conn.commit()
    conn.close()
    gw_env.init_db()
    gw_env.init_db()
    conn = gw_env.get_db()
    assert [(r["id"], r["own_model_only"]) for r in conn.execute("SELECT * FROM api_keys")] == [("k1", 0)]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == gw_env.SCHEMA_VERSION == 4
    # What the version before this one writes and reads.
    conn.execute("INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) "
                 "VALUES ('k2', 'h2', 'sk-munin-2', 'u7', 'new', '2027')")
    assert conn.execute("SELECT own_model_only FROM api_keys WHERE id = 'k2'").fetchone()[0] == 0
    conn.close()
