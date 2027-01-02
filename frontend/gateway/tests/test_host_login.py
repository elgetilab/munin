"""Embedded mode (host_login.py): the host's secret and user, the directory,
the role answers and /paper. test_host_login_off.py: nothing of it is there
without MUNIN_EMBEDDED.
"""
import asyncio
import json
import logging
import re
import sqlite3
from pathlib import Path

import httpx
import pytest

import host_login
import host_page

from .test_user_blocks import (AUTH_TOKEN, BLOCKED, GATEWAY_TOKEN, RAW, add_key, calls, no_backend,  # noqa: F401
                               set_block, until, world)

TOKEN, NEXT = "h" * 40, "n" * 40
ORIGIN = "https://lab.example.edu"
ENV = {"MUNIN_EMBEDDED": "1", "MUNIN_HOST_TOKEN": TOKEN, "MUNIN_HOST_TOKEN_NEXT": NEXT,
       "MUNIN_HOST_ORIGIN": f"{ORIGIN}, http://localhost:3000",
       "MUNIN_PUBLIC_URL": f"{ORIGIN}/munin", "MUNIN_GATEWAY_TOKEN": GATEWAY_TOKEN, "KB_GATE_TOKEN": AUTH_TOKEN}
HOST = {"X-Munin-Host-Token": TOKEN}
ROLE = {"Authorization": f"Bearer {AUTH_TOKEN}"}


def user(uid="ada", **more):
    return {**HOST, "X-Munin-Host-User": uid, "Origin": ORIGIN, **more}


@pytest.fixture(autouse=True)
def embedded(monkeypatch):
    """Before gw_env imports main, which reads these."""
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("ADMIN_EMAILS", "boss@example.org")


@pytest.fixture
def seen(gw_env, monkeypatch):
    """The requests that reached the backend. munin-auth must never be asked."""
    got: list[httpx.Request] = []

    def handler(request):
        got.append(request)

        async def body():       # may be streamed on
            yield b'{"ok": true}'
        return httpx.Response(200, content=body())

    async def never(owner):
        raise AssertionError("munin-auth does not run in embedded mode")

    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url="http://cluster", transport=httpx.MockTransport(handler),
        headers={"X-Munin-Gateway-Token": GATEWAY_TOKEN}))
    monkeypatch.setattr(gw_env, "_ask_auth", never)
    return got


def put(client, uid="ada", **entry):
    r = client.put(f"/host/users/{uid}", headers=HOST, json={"name": "Ada", **entry})
    assert r.status_code == 200, r.text
    return r.json()


def code(r):
    return r.status_code, r.json()["error"]["code"]


# ── Settings ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("change, says", [
    ({"MUNIN_HOST_TOKEN": ""}, "MUNIN_HOST_TOKEN"),
    ({"MUNIN_GATEWAY_TOKEN": " "}, "MUNIN_GATEWAY_TOKEN"),
    ({"KB_GATE_TOKEN": None}, "KB_GATE_TOKEN"),
    ({"MUNIN_HOST_ORIGIN": ""}, "MUNIN_HOST_ORIGIN"),
    ({"MUNIN_HOST_ORIGIN": " , "}, "MUNIN_HOST_ORIGIN"),
    ({"MUNIN_HOST_TOKEN": "x" * 31}, "at least 32"),
    ({"MUNIN_HOST_TOKEN_NEXT": "x" * 31}, "at least 32"),
    ({"MUNIN_HOST_TOKEN": "x" * 31 + "ä"}, "ASCII"),
    ({"MUNIN_GATEWAY_TOKEN": TOKEN}, "different"),
    ({"KB_GATE_TOKEN": TOKEN}, "different"),
    ({"KB_GATE_TOKEN": GATEWAY_TOKEN}, "different"),
    ({"MUNIN_GATEWAY_TOKEN": NEXT}, "different"),
    ({"MUNIN_HOST_ORIGIN": "https://lab.example.edu/munin"}, "without a path"),
    ({"MUNIN_HOST_ORIGIN": "https://lab.example.edu/"}, "slash"),
    ({"MUNIN_HOST_ORIGIN": "lab.example.edu"}, "scheme"),
    ({"MUNIN_HOST_ORIGIN": f"{ORIGIN},*"}, "not an origin"),
    ({"MUNIN_EMBEDDED": "ja"}, "MUNIN_EMBEDDED"),
    ({"MUNIN_PUBLIC_URL": ""}, "MUNIN_PUBLIC_URL"),
    ({"MUNIN_PUBLIC_URL": ORIGIN}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": "/munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}//evil.example/munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/munin//"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/a/../munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f'{ORIGIN}/mu"nin'}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/munin?x=1"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/munin\n/x"}, "the path for Munin"),
    # Retrieval puts the setting in front of its links as it is.
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN} /munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}\n/munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}\u00a0/munin"}, "the path for Munin"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/m%C3%BCnin"}, "letters, digits"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/api"}, "must not begin with /api"),
    ({"MUNIN_PUBLIC_URL": f"{ORIGIN}/shared/munin/"}, "must not begin with /shared"),
    ({"MUNIN_PUBLIC_URL": "https://other.example.edu/munin"}, "not one of the addresses"),
    ({"MUNIN_PUBLIC_URL": "http://lab.example.edu/munin"}, "not one of the addresses"),
    ({"MUNIN_PUBLIC_URL": "https://me:pw@lab.example.edu/munin"}, "MUNIN_PUBLIC_URL: .* is not an origin"),
])
def test_does_not_start_and_says_why(change, says):
    with pytest.raises(ValueError, match=says) as e:
        host_login.load({**ENV, **change})
    assert TOKEN not in str(e.value) and NEXT not in str(e.value)


def test_the_gateway_itself_stops(gw_env, monkeypatch):
    import importlib
    monkeypatch.setenv("MUNIN_HOST_TOKEN", "short")
    with pytest.raises(SystemExit, match="at least 32"):
        importlib.reload(gw_env)


def test_settings():
    s = host_login.load({**ENV, "MUNIN_HOST_ORIGIN": "https://Lab.example.edu:443, http://[::1]:8080,http://a:80"})
    assert s.base == "/munin/"
    assert s.origins == {"https://lab.example.edu", "http://[::1]:8080", "http://a"}
    assert s.tokens == (TOKEN.encode(), NEXT.encode())
    assert TOKEN not in repr(s)
    assert len(host_login.load({**ENV, "MUNIN_HOST_TOKEN_NEXT": ""}).tokens) == 1
    assert host_login.load({**ENV, "MUNIN_EMBEDDED": "0"}) is None
    for url, base in (("HTTPS://LAB.example.edu:443/Apps/ai.v2/", "/Apps/ai.v2/"), ("http://localhost:3000/m", "/m/")):
        assert host_login.load({**ENV, "MUNIN_PUBLIC_URL": url}).base == base


def test_a_second_secret_is_mentioned_at_the_start(gw_env, monkeypatch, caplog):
    """Forgotten after a change, it would stay valid when the first one is replaced because it leaked."""
    import importlib
    monkeypatch.setenv("MUNIN_HOST_TOKEN_NEXT", TOKEN)
    importlib.reload(gw_env)
    assert "MUNIN_HOST_TOKEN_NEXT" in caplog.text and TOKEN not in caplog.text
    caplog.clear()
    monkeypatch.setenv("MUNIN_HOST_TOKEN_NEXT", "")
    importlib.reload(gw_env)
    assert "MUNIN_HOST_TOKEN_NEXT" not in caplog.text


# ── A user's request ─────────────────────────────────────────────────────────

def test_the_directory_says_who_it_is(client, seen):
    put(client, email="Ada@Example.org", groups=[{"id": "phys", "name": "Physik"}, {"id": "b", "name": "B"}])
    forged = [("X-Munin-User", "u1"), ("x-munin-user", "h-eve"), ("X-Munin-Email", "boss@example.org"),
              ("X-Munin-Name", "Boss"), ("X-Munin-Role", "admin"), ("X-Munin-Group", "hg-x"),
              ("X-Munin-Auth-Source", "api_key"), ("X-Munin-Gateway-Token", "forged"),
              ("X-Munin-Ephemeral", "true"), ("X-Munin-Egress", "off")]
    r = client.get("/api/chats", headers=[*user().items(), *forged])
    assert r.status_code == 200
    sent = [(k.lower(), v) for k, v in seen[0].headers.multi_items() if k.lower().startswith("x-munin-")]
    assert sorted(sent) == [("x-munin-auth-source", "browser"), ("x-munin-email", "ada@example.org"),
                            ("x-munin-gateway-token", GATEWAY_TOKEN), ("x-munin-name", "Ada"),
                            ("x-munin-user", "h-ada")]
    assert client.get("/api/usage/admin", headers=[*user().items(), *forged]).status_code == 403


def test_the_app_sees_only_the_directorys_headers(gw_env):
    """What the routes read, name and group included."""
    gw_env.init_db()
    host_login._gw = gw_env
    host_login._save("ada", "Zoë 李", None, True, [("phys", "Physik")])
    seen = {}

    async def app(scope, receive, send):
        seen["headers"] = scope["headers"]
    layer = host_login.HostLogin(app, gw_env.HOST_SETTINGS)
    headers = [(b"X-Munin-Role", b"x"), (b"x-munin-host-token", TOKEN.encode()), (b"x-munin-host-user", b"ada"),
               (b"authorization", b"Basic abc"), (b"accept", b"*/*")]
    asyncio.run(layer({"type": "http", "path": "/api/x", "method": "GET", "headers": headers}, None, None))
    assert seen["headers"] == [
        (b"accept", b"*/*"), (b"x-munin-user", b"h-ada"), (b"x-munin-email", b"h-ada"),
        (b"x-munin-name", "Zoë 李".encode()), (b"x-munin-role", b"admin"), (b"x-munin-group", b"hg-phys")]


def test_websockets_are_closed(gw_env):
    sent = []

    async def send(m):
        sent.append(m)
    asyncio.run(host_login.HostLogin(None, gw_env.HOST_SETTINGS)({"type": "websocket", "path": "/"}, None, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_every_route_needs_the_secret(client, gw_env, seen):
    put(client)
    add_key(gw_env, owner="h-ada")
    forged = {"X-Munin-User": "h-ada", "X-Munin-Email": "a@example.org", "X-Munin-Role": "admin",
              "X-Munin-Gateway-Token": GATEWAY_TOKEN, "X-Munin-Host-User": "ada", "Origin": ORIGIN}
    todo = [*calls(gw_env.app, public=False), *calls(gw_env.app, public=True), ("GET", "/no/such/route")]
    assert len(todo) > 50
    for method, path in todo:
        if path in ("/health", "/api/system"):
            continue
        for headers in (forged, {**forged, "X-Munin-Host-Token": TOKEN[:-1]}, {**forged, "X-Munin-Host-Token": ""}):
            r = client.request(method, path, headers=headers)
            assert r.status_code in (401, 403), (method, path)
            if path == "/host/check-role":
                assert code(r) == (401, "unauthorized")
            elif host_login._under(path, *host_login.REFUSED):
                assert code(r) == (403, "not_in_embedded_mode")
            else:
                assert code(r) == (401, "host_required"), (method, path)
    twice = [("X-Munin-Host-Token", TOKEN), ("X-Munin-Host-Token", TOKEN), ("X-Munin-Host-User", "ada")]
    assert code(client.get("/api/chats", headers=twice)) == (401, "host_required")
    assert seen == []


def test_only_health_and_system_are_open(client, gw_env, seen):
    add_key(gw_env)
    key = {"Authorization": f"Bearer {RAW}"}
    assert client.get("/health").status_code == 200
    assert client.get("/api/system", headers={"X-Munin-User": "u1"}).status_code == 200
    seen.clear()
    # Other methods on these paths reach the catch-all, where an API key would count.
    assert code(client.post("/api/system", headers=key)) == (403, "not_in_embedded_mode")
    assert code(client.post("/api/system")) == (401, "host_required")
    assert code(client.get("/health/x")) == (401, "host_required")
    assert code(client.get("/api/tags")) == (401, "host_required")
    assert seen == []


def test_the_next_secret_works_too(client, seen):
    put(client)
    assert client.get("/api/chats", headers={**user(), "X-Munin-Host-Token": NEXT}).status_code == 200
    assert client.get("/host/users/ada", headers={"X-Munin-Host-Token": NEXT}).status_code == 200


def test_unknown_and_malformed_ids(client, seen):
    put(client)
    assert code(client.get("/api/chats", headers=user("eve"))) == (403, "unknown_user")
    for bad in ("Ada", "h ada", "", ".ada", "a" * 65, "ada,eve", "a@b.c", "a/b", "adä".encode()):
        assert code(client.get("/api/chats", headers=user(bad))) == (400, "invalid_request"), bad
    assert code(client.get("/api/chats", headers=HOST)) == (400, "invalid_request")
    # A host that adds its header without removing the client's.
    twice = [*user().items(), ("X-Munin-Host-User", "eve")]
    assert code(client.get("/api/chats", headers=twice)) == (400, "invalid_request")
    assert "Capital" in client.get("/api/chats", headers=user("Ada")).json()["error"]["message"]
    assert seen == []


def test_api_keys_and_munin_code_are_refused(client, gw_env, seen):
    put(client, admin=True)
    add_key(gw_env, owner="h-ada")
    for scheme in ("Bearer", "bearer"):
        for who in ({}, user()):
            for path in ("/api/chats", "/v1/models", "/paper/10.1/x/pdf"):
                r = client.get(path, headers={**who, "Authorization": f"{scheme} {RAW}"})
                assert code(r) == (403, "not_in_embedded_mode")
    for method, path in (("GET", "/api/keys"), ("POST", "/api/keys"), ("DELETE", "/api/keys/k"), ("PATCH", "/api/keys/k"),
                         ("POST", "/api/munin-code/connect"), ("POST", "/munin-code/redeem"),
                         ("GET", "/munin-code/settings.json")):
        assert code(client.request(method, path, headers=user())) == (403, "not_in_embedded_mode")
        # A route's pattern matches with a newline at the end as well.
        assert code(client.request(method, path + "%0A", headers=user(), json={"name": "k"})) == (400, "invalid_path")
    for path in ("/host/check-role%0A", "/health%0A", "/api/chats%00"):
        assert code(client.get(path, headers=HOST)) == (400, "invalid_path")
    assert seen == []


def test_no_key_is_made_even_past_the_layer(client, gw_env):
    """The second lock: a key in the database would be valid once this mode is off."""
    made = asyncio.run(gw_env.create_key(None, None))
    assert made.status_code == 403 and b"not_in_embedded_mode" in made.body


def test_changes_need_the_hosts_origin(client, seen):
    put(client)
    who = user()
    del who["Origin"]
    for bad in ({}, {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ORIGIN + "/"},
                {"Origin": "http://lab.example.edu"}, {"Origin": ORIGIN + ".evil.example"},
                {"Referer": ORIGIN + "/munin/"}):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert code(client.request(method, "/api/chats", headers={**who, **bad})) == (403, "wrong_origin")
    assert code(client.post("/api/chats", headers=[*user().items(), ("Origin", ORIGIN)])) == (403, "wrong_origin")
    assert seen == []
    assert client.get("/api/chats", headers=who).status_code == 200
    for good in (ORIGIN, "http://localhost:3000"):
        assert client.post("/api/chats", headers={**who, "Origin": good}).status_code == 200


def test_directory_not_readable_is_503(client, gw_env, seen, monkeypatch):
    put(client)

    def broken():
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(gw_env, "get_db", broken)
    for r in (client.get("/api/chats", headers=user()), client.get("/host/users/ada", headers=HOST),
              client.put("/host/users/ada", headers=HOST, json={"name": "x"}),
              client.get("/host/check-role", params={"email": "h-ada"}, headers=ROLE)):
        assert r.status_code == 503, r.text
    assert code(client.get("/api/chats", headers=user())) == (503, "directory_unavailable")
    assert seen == []


def test_admin_rights_come_from_the_directory_only(client, gw_env, seen):
    put(client, email="boss@example.org")       # in ADMIN_EMAILS
    assert code(client.get("/api/usage/admin", headers=user())) == (403, "forbidden")
    assert client.get("/api/usage/me", headers=user()).json()["is_admin"] is False
    assert gw_env.ADMIN_EMAILS == set()
    put(client, admin=True)                     # without an address
    assert client.get("/api/usage/admin", headers=user()).status_code == 200
    assert client.get("/api/admin/user-blocks", headers=user()).status_code == 200
    put(client)
    assert client.get("/api/usage/admin", headers=user()).status_code == 403


def test_an_address_lifts_no_limit(client, gw_env, seen):
    """configure.sh writes "unlimited" for the installer's address, and the host decides who has it."""
    gw_env.quotas_config["overrides"].update({"ada@example.org": {"unlimited": True}, "h-ada": {"tokens_per_month": 7}})
    put(client, email="ada@example.org")
    put(client, "eve", email="ada@example.org")
    put(client, "root", admin=True)
    assert client.get("/api/usage/me", headers=user()).json()["current_month"]["tokens_limit"] == 7
    assert client.get("/api/usage/me", headers=user("eve")).json()["current_month"]["unlimited"] is False


def test_limits_and_pause_of_api_keys_are_closed_for_admins_too(client):
    put(client, "root", admin=True)
    for method, path in (("GET", ""), ("GET", "/h-ada"), ("PUT", "/h-ada"), ("POST", "/h-ada/grant"), ("POST", "/h-ada/reset")):
        r = client.request(method, f"/api/admin/api-access{path}", headers=user("root"))
        assert code(r) == (403, "not_in_embedded_mode"), (method, path)


# ── Directory ────────────────────────────────────────────────────────────────

def test_put_replaces_the_whole_entry(client):
    full = put(client, name="李 明", email="A@Example.org", admin=True,
               groups=[{"id": "z", "name": "Зет"}, {"id": "a", "name": "A"}])
    assert {k: full[k] for k in ("id", "user_key", "name", "email", "admin", "groups", "blocked")} == {
        "id": "ada", "user_key": "h-ada", "name": "李 明", "email": "a@example.org", "admin": True,
        "groups": [{"id": "z", "name": "Зет"}, {"id": "a", "name": "A"}], "blocked": False}
    assert client.get("/host/users/ada", headers=HOST).json() == full
    bare = put(client, email=None)
    assert (bare["name"], bare["email"], bare["admin"], bare["groups"]) == ("Ada", None, False, [])
    assert bare["created_at"] == full["created_at"]
    assert code(client.get("/host/users/eve", headers=HOST)) == (404, "unknown_user")
    assert client.delete("/host/users/ada", headers=HOST).status_code == 405


def test_a_group_has_one_name(client):
    put(client, "ada", groups=[{"id": "g", "name": "Old"}])
    put(client, "bob", groups=[{"id": "g", "name": "New"}])
    assert client.get("/host/users/ada", headers=HOST).json()["groups"] == [{"id": "g", "name": "New"}]


@pytest.mark.parametrize("entry", [
    None, [], "x", {}, {"name": ""}, {"name": "  "}, {"name": 5}, {"name": "a\nb"}, {"name": "a\x00"},
    {"name": "x" * 201}, {"name": "a\u202eb"}, {"name": "\ud800"},
    {"name": "A", "admn": True}, {"name": "A", "admin": 1}, {"name": "A", "admin": "true"}, {"name": "A", "admin": None},
    {"name": "A", "email": "nobody"}, {"name": "A", "email": "a@b@c"}, {"name": "A", "email": "a b@c.d"},
    {"name": "A", "email": "jörg@example.org"}, {"name": "A", "email": "a@b\r\nX-Munin-Role:admin"},
    {"name": "A", "email": "a@" + "b" * 253}, {"name": "A", "email": 5}, {"name": "A", "email": "h-eve"},
    {"name": "A", "groups": None}, {"name": "A", "groups": {}}, {"name": "A", "groups": ["g"]},
    {"name": "A", "groups": [{"id": "G", "name": "G"}]}, {"name": "A", "groups": [{"id": "g"}]},
    {"name": "A", "groups": [{"id": "g", "name": "a\tb"}]}, {"name": "A", "groups": [{"id": "g", "name": "G", "x": 1}]},
    {"name": "A", "groups": [{"id": "g", "name": "G"}, {"id": "g", "name": "H"}]},
    {"name": "A", "groups": [{"id": f"g{i}", "name": "G"} for i in range(101)]},
])
def test_bad_entries_change_nothing(client, entry):
    before = put(client, admin=True, groups=[{"id": "g", "name": "G"}])
    r = client.put("/host/users/ada", headers=HOST, content=json.dumps(entry))
    assert code(r) == (400, "invalid_request")
    assert client.get("/host/users/ada", headers=HOST).json() == before


def test_limits_are_inclusive_and_bad_json_is_400(client):
    put(client, "a" * 64, name="x" * 200, groups=[{"id": f"g{i}", "name": "G"} for i in range(100)])
    for raw in (b"", b"{", b"\xff", b"[" * 100_000):
        assert code(client.put("/host/users/ada", headers=HOST, content=raw)) == (400, "invalid_request")


@pytest.mark.parametrize("bad", ["Ada", "a" * 65, "-a", "a b", "a@b.c", "%C3%A4"])
def test_bad_ids_in_the_directory(client, bad):
    for method, path in (("PUT", ""), ("GET", ""), ("PUT", "/block"), ("DELETE", "/block")):
        r = client.request(method, f"/host/users/{bad}{path}", headers=HOST)
        assert code(r) == (400, "invalid_request")
        assert "Capital" in r.json()["error"]["message"]


def test_a_users_request_cannot_reach_the_directory(client, seen):
    """The host proxies /munin/host/... by mistake: right secret, but a user's."""
    before = put(client)
    for extra in ({"X-Munin-Host-User": "ada"}, {"X-Munin-User": "u1"}, {"X-Munin-Role": "admin"},
                  {"X-Munin-Email": "x"}, {"X-Munin-Gateway-Token": "x"}):
        for method, path in (("PUT", "ada"), ("GET", "ada"), ("PUT", "ada/block"), ("DELETE", "ada/block")):
            r = client.request(method, f"/host/users/{path}", headers={**HOST, "Origin": ORIGIN, **extra},
                               json={"name": "Eve", "admin": True})
            assert code(r) == (404, "not_found")
    assert client.get("/host/users/ada", headers=HOST).json() == before


# ── Who is this ──────────────────────────────────────────────────────────────

def test_check_role_answers_like_munin_auth(client):
    put(client, email="ada@example.org", admin=True, groups=[{"id": "phys", "name": "Physik"}, {"id": "b", "name": "B"}])
    put(client, "bob", name="Bob")

    def ask(who):
        return client.get("/host/check-role", params={"email": who}, headers=ROLE)
    ada = {"user": "h-ada", "email": "ada@example.org", "name": "Ada", "role": "admin", "group": "hg-phys",
           "groups": [{"key": "hg-phys", "slug": "hg-phys", "name": "Physik"}, {"key": "hg-b", "slug": "hg-b", "name": "B"}],
           "allowed_kb_contribution": False}
    for who in ("h-ada", " ADA@example.org "):
        assert ask(who).json() == ada
    assert ask("h-bob").json() == {"user": "h-bob", "email": None, "name": "Bob", "role": "user", "group": None,
                                   "groups": [], "allowed_kb_contribution": False}
    for who in ("ada", "u12", "h-eve", "eve@example.org", "hg-phys", "h-"):
        r = ask(who)
        assert (r.status_code, r.json()["role"]) == (404, None), who
    assert ask("").status_code == 400
    put(client, "bob", email="ADA@example.org")
    assert ask("ada@example.org").status_code == 404      # whose is it?
    assert ask("h-ada").status_code == 200


def test_check_role_is_for_retrieval_only(client):
    put(client)
    url = "/host/check-role?email=h-ada"
    for headers in ({}, HOST, user(), {"Authorization": f"Bearer {TOKEN}"}, {"Authorization": "Bearer "},
                    {"Authorization": AUTH_TOKEN}, [*ROLE.items(), *ROLE.items()]):
        assert code(client.get(url, headers=headers)) == (401, "unauthorized")
    for extra in (HOST, user(), {"X-Munin-User": "u1"}):
        assert code(client.get(url, headers={**ROLE, **extra})) == (404, "not_found")
    assert code(client.get("/host/users/ada", headers=ROLE)) == (401, "host_required")


def test_who_am_i_has_munin_auths_form(client, seen):
    put(client, name="Zoë 李", email="Zoe@example.org", admin=True)
    put(client, "bob", name="Bob")
    r = client.get("/auth/me", headers={**user(), "X-Munin-User": "h-bob"})
    assert (r.status_code, r.headers["cache-control"]) == (200, "no-store")
    assert r.json() == {"email": "zoe@example.org", "login_email": "zoe@example.org", "user": "h-ada", "name": "Zoë 李",
                        "full_name": "Zoë 李", "nickname": "", "avatar": ""}
    bob = client.get("/auth/me", headers=user("bob")).json()
    assert (bob["user"], bob["email"], bob["login_email"]) == ("h-bob", "", "")
    # The same fields as munin-auth, read from its source: it cannot be imported here.
    source = (Path(__file__).parents[2] / "auth/main.py").read_text(encoding="utf-8")
    answer = source.split('@app.get("/auth/me")')[1].split("return JSONResponse({\n")[1].split("})")[0]
    assert re.findall(r'^ +"(\w+)":', answer, re.M) == list(bob)
    for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        assert client.request(method, "/auth/me", headers=user()).status_code == 404, method
    for path in ("/auth", "/auth/", "/auth/check", "/auth/me/", "/auth/me/x", "/auth/emails", "/login", "/logout"):
        assert client.get(path, headers=user(), follow_redirects=False).status_code == 404, path
    assert code(client.get("/auth/me")) == (401, "host_required")
    assert code(client.get("/auth/me", headers=user("eve"))) == (403, "unknown_user")
    assert seen == []


def test_admins_see_everybody(client, gw_env, seen, monkeypatch):
    put(client, "root", name="root", admin=True)
    put(client, "a1", name="Émile", email="e@example.org", groups=[{"id": "z", "name": "Zoo"}, {"id": "b", "name": "Büro"}])
    put(client, "a2", name="anna")
    put(client, "a0", name="Anna")
    set_block(gw_env, "h-a2")

    def ask(**params):
        r = client.get("/api/admin/host-users", headers=user("root"), params=params)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        return [u["key"] for u in r.json()["users"]], r.json()["total"]
    assert ask() == (["h-a0", "h-a2", "h-root", "h-a1"], 4)
    assert ask(limit=2) == (["h-a0", "h-a2"], 4)
    assert ask(limit=2, offset=3) == (["h-a1"], 4)
    assert ask(offset=9) == ([], 4)
    assert ask(q=" ANNA ", limit=1) == (["h-a0"], 2)
    for q in ("émile", "e@EXAMPLE", "h-a1", "büro"):
        assert ask(q=q) == (["h-a1"], 1), q
    assert ask(q="%") == ([], 0)
    users = {u["key"]: u for u in client.get("/api/admin/host-users", headers=user("root")).json()["users"]}
    one = users["h-a1"]
    assert one.pop("created_at") and one.pop("updated_at")
    assert one == {"key": "h-a1", "name": "Émile", "email": "e@example.org", "groups": ["Zoo", "Büro"],
                   "admin": False, "blocked": False}
    assert users["h-a2"]["blocked"] is True and users["h-a2"]["email"] is None and users["h-root"]["admin"] is True
    for bad in ({"limit": "0"}, {"limit": "-1"}, {"limit": "x"}, {"offset": "-1"}, {"limit": ""}):
        r = client.get("/api/admin/host-users", headers=user("root"), params=bad)
        assert code(r) == (400, "invalid_request"), bad
    assert code(client.get("/api/admin/host-users", headers=user("a1"))) == (403, "forbidden")
    assert code(client.get("/api/admin/host-users")) == (401, "host_required")

    def broken():
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(host_login, "everybody", broken)
    assert code(client.get("/api/admin/host-users", headers=user("root"))) == (503, "directory_unavailable")
    assert seen == []


# ── Blocking ─────────────────────────────────────────────────────────────────

def test_blocked_user_is_refused_on_every_route(client, gw_env, seen):
    put(client, admin=True)
    set_block(gw_env, "h-ada")
    for public in (False, True):
        for method, path in calls(gw_env.app, public=public):
            if path in ("/health", "/api/system") or path.startswith("/host") or \
                    host_login._under(path, *host_login.REFUSED) or host_page.is_file(path):
                continue
            assert client.request(method, path, headers=user()).json() == BLOCKED, (method, path)
    assert seen == []


def test_block_needs_no_entry_and_the_last_change_wins(client, seen, gw_env, monkeypatch):
    async def deliver(key, blocked):
        return []
    monkeypatch.setattr(gw_env.user_blocks, "deliver", deliver)
    r = client.put("/host/users/ada/block", headers=HOST, json={"reason": "left"})
    assert r.status_code == 200
    assert {k: v for k, v in r.json().items() if k != "at"} == {
        "user_key": "h-ada", "blocked": True, "reason": "left", "by": "host", "confirmed": True, "waiting": []}
    assert put(client)["blocked"] is True       # registering does not unblock
    assert client.get("/api/chats", headers=user()).json() == BLOCKED
    assert client.delete("/host/users/ada/block", headers=HOST).json()["blocked"] is False
    assert client.get("/api/chats", headers=user()).status_code == 200

    put(client, "root", admin=True)
    path = "/api/admin/user-blocks/h-ada"
    assert client.put(path, headers=user("root"), json={"blocked": True}).json()["by"] == "h-root"
    assert client.get("/api/chats", headers=user()).json() == BLOCKED
    assert client.delete("/host/users/ada/block", headers=HOST).status_code == 200
    assert client.get("/api/chats", headers=user()).status_code == 200
    own = client.put("/api/admin/user-blocks/h-root", headers=user("root"), json={"blocked": True})
    assert code(own) == (409, "cannot_block_yourself")

    assert client.put("/host/users/ada/block", headers=HOST).status_code == 200     # without a body
    for bad in (b"[]", b"{", b'{"reason": 5}', b'{"blocked": false}', json.dumps({"reason": "x" * 501}).encode()):
        assert code(client.put("/host/users/ada/block", headers=HOST, content=bad)) == (400, "invalid_request")


def test_block_stops_a_stream_and_asks_only_real_targets(world):  # noqa: F811
    async def go():
        async with world(sync=True, up=("cluster",)) as w:        # munin-auth is down
            async with httpx.AsyncClient(base_url=w.gateway.url, headers=HOST, timeout=10) as host:
                await host.put("/host/users/ada", json={"name": "Ada", "email": "same@example.org"})
                add_key(w.gw, owner="same@example.org")     # from before, and somebody else's now
                async with host.stream("POST", "/api/chat/completions", headers=user(), json={"stream": True}) as r:
                    assert r.status_code == 200
                    chunks = r.aiter_bytes()
                    await anext(chunks)
                    answer = (await host.put("/host/users/ada/block")).json()
                    assert (answer["confirmed"], answer["waiting"]) == (True, [])
                    with pytest.raises(httpx.RemoteProtocolError):
                        async for _ in chunks:
                            pass
                await until(lambda: w.cluster.closed == ["/api/chat/completions"])
                assert w.cluster.blocked == {"h-ada"}       # not the address
                assert (await host.get("/api/chats", headers=user())).json() == BLOCKED

                await w.servers["cluster"].down()
                answer = (await host.delete("/host/users/ada/block")).json()
                assert (answer["confirmed"], answer["waiting"]) == (False, ["backend"])
                await w.servers["cluster"].up()
                await until(lambda: not w.cluster.blocked)
                assert [t.name for t in w.gw.user_blocks.targets()] == ["backend"]
    asyncio.run(go())


# ── /paper ───────────────────────────────────────────────────────────────────

ODD = "/paper/10.1002/(SICI)1097-0258(19980815/30)17:15%2F16%3C1661::AID%3F-SIM%23968%3E3.0.CO;2-2/pdf"


def test_paper_keeps_the_path_as_sent(world):  # noqa: F811
    """Over real connections: httpx in a test client would tidy the path up."""
    async def ask(port, path, *more):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        lines = [f"GET {path} HTTP/1.1", "Host: x", "Connection: close", f"X-Munin-Host-Token: {TOKEN}",
                 "X-Munin-Host-User: ada", *more]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = await reader.read()
        writer.close()
        return data

    async def go():
        got = {}

        async def retrieval(scope, receive, send):
            if scope["type"] == "lifespan":
                return
            got.update(raw=scope["raw_path"], query=scope["query_string"], headers=dict(scope["headers"]))
            await send({"type": "http.response.start", "status": 206, "headers": [
                (b"content-type", b"application/pdf"), (b"content-range", b"bytes 0-3/9"),
                (b"content-length", b"4"), (b"x-internal", b"1")]})
            await send({"type": "http.response.body", "body": b"%PDF"})
        async with world(up=()) as w:
            w.servers["cluster"].app = retrieval
            await w.servers["cluster"].up()
            async with httpx.AsyncClient(base_url=w.gateway.url, headers=HOST) as host:
                await host.put("/host/users/ada", json={"name": "Ada"})
            for path in (ODD, "/paper/10.1/x/pdf/exists", "/paper/10.1%2Fx/enriched", "/paper/10.1//x/pdf",
                         "/paper/10.1/%252e%252e/pdf", "/paper/10.1/100%25/pdf"):
                got.clear()
                answer = await ask(w.gateway.port, path + "?a=%2F&b", "Range: bytes=0-3", "X-Munin-User: u1")
                assert answer.startswith(b"HTTP/1.1 206") and answer.endswith(b"%PDF"), path
                assert (got["raw"], got["query"]) == (path.encode(), b"a=%2F&b")
                assert got["headers"][b"range"] == b"bytes=0-3"
                assert got["headers"][b"x-munin-user"] == b"h-ada"
                assert got["headers"][b"x-munin-gateway-token"] == GATEWAY_TOKEN.encode()
                assert b"x-munin-host-token" not in got["headers"] and b"x-munin-host-user" not in got["headers"]
                assert b"content-range: bytes 0-3/9" in answer and b"x-internal" not in answer
            got.clear()
            for path in ("/paper/../metrics/pdf", "/paper/%2e%2e/admin/pdf", "/paper/a/..%2f..%2fapi/x/pdf",
                         "/paper/./x/pdf", "/paper/x/%2E%2E/%2e%2e/api/chats/pdf"):
                assert b"invalid_path" in await ask(w.gateway.port, path), path
            for path in ("/paper/10.1/x", "/paper/10.1/x/pdf/", "/paper/10.1/x/delete", "/paper//pdf", "/paper/pdf",
                         "/metrics", "/sources", "/search/hybrid", "/retrieve"):
                assert b"HTTP/1.1 404" in await ask(w.gateway.port, path), path
            assert not got
            await w.servers["cluster"].down()
            assert b"HTTP/1.1 502" in await ask(w.gateway.port, "/paper/10.1/x/pdf")
    asyncio.run(go())


def test_paper_is_for_known_unblocked_users(client, gw_env, seen):
    assert code(client.get("/paper/10.1/x/pdf")) == (401, "host_required")
    assert code(client.get("/paper/10.1/x/pdf", headers=user())) == (403, "unknown_user")
    put(client)
    assert client.get("/paper/10.1/x/pdf", headers=user()).status_code == 200
    assert client.post("/paper/10.1/x/pdf", headers=user()).status_code == 405
    set_block(gw_env, "h-ada")
    seen.clear()
    assert client.get("/paper/10.1/x/pdf", headers=user()).json() == BLOCKED
    assert seen == []


def test_no_token_in_the_log(client, seen, caplog):
    caplog.set_level(logging.DEBUG)
    put(client)
    client.get("/api/chats", headers=user())
    client.get("/api/chats", headers={**user(), "X-Munin-Host-Token": "wrong-secret"})
    client.get("/host/check-role?email=h-ada", headers=ROLE)
    client.put("/host/users/ada/block", headers=HOST)
    ours = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("asyncio"))
    assert "h-ada" in ours
    for secret in (TOKEN, NEXT, AUTH_TOKEN, GATEWAY_TOKEN, "wrong-secret"):
        assert secret not in ours


def test_the_wish_for_our_own_model_only_is_no_identity_header(client, gw_env, seen):
    """Every other header of ours is taken off. This one would be lost without a word."""
    put(client)
    gw_env.http_client._transport = httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(
        200, json={"own_model_only": True}))
    for value, want in (("1", "1"), ("0", None)):
        seen.clear()
        r = client.post("/api/chat/completions", headers=user(**{"X-Munin-Own-Model-Only": value, "X-Munin-Role": "admin"}), json={})
        assert r.status_code == 200 and seen[-1].headers.get("x-munin-own-model-only") == want
    assert client.post("/api/chat/completions", headers=user(**{"X-Munin-Own-Model-Only": "x"}), json={}).status_code == 400
