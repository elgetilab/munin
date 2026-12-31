"""Without MUNIN_EMBEDDED the other settings do nothing and the gateway is as
before: the host's headers count for nothing, /host and /paper do not exist.
"""
import sqlite3

import pytest

from .test_user_blocks import KEY, USER, add_key, no_backend  # noqa: F401

TOKEN = "h" * 40


@pytest.fixture(autouse=True, params=[None, "", "0"])
def switched_off(request, monkeypatch):
    if request.param is None:
        monkeypatch.delenv("MUNIN_EMBEDDED", raising=False)
    else:
        monkeypatch.setenv("MUNIN_EMBEDDED", request.param)
    monkeypatch.setenv("MUNIN_HOST_TOKEN", TOKEN)
    monkeypatch.setenv("MUNIN_HOST_ORIGIN", "not even an origin")
    monkeypatch.setenv("KB_GATE_TOKEN", "kb")
    monkeypatch.setenv("ADMIN_EMAILS", "person@example.org")


def test_nothing_is_added(gw_env):
    assert [m.cls.__name__ for m in gw_env.app.user_middleware] == ["BlockGuard"]
    assert not [r.path for r in gw_env.app.routes if r.path.startswith(("/host", "/paper"))]
    assert gw_env.ADMIN_EMAILS == {"person@example.org"}
    assert [t.name for t in gw_env.user_blocks.targets()] == ["munin-auth", "backend"]


def test_host_and_paper_are_404(client, no_backend):  # noqa: F811
    host = {"X-Munin-Host-Token": TOKEN}
    for headers in (host, {**host, "X-Munin-Host-User": "ada"}, USER, {"Authorization": "Bearer kb"}):
        for method, path in (("PUT", "/host/users/ada"), ("GET", "/host/users/ada"), ("PUT", "/host/users/ada/block"),
                             ("GET", "/host/check-role?email=h-ada"), ("GET", "/paper/10.1/x/pdf")):
            assert client.request(method, path, headers=headers).status_code == 404
    assert no_backend == []


def test_requests_are_as_before(client, gw_env, no_backend):  # noqa: F811
    host = {"X-Munin-Host-Token": TOKEN, "X-Munin-Host-User": "ada"}
    assert client.get("/api/chats", headers=host).status_code == 401
    assert client.get("/api/chats", headers=USER).status_code == 200
    assert client.post("/api/chats", headers={**USER, "Origin": "https://elsewhere.example"}).status_code == 200
    assert client.get("/api/usage/admin", headers=USER).status_code == 200      # by ADMIN_EMAILS
    add_key(gw_env)
    assert client.get("/api/chats", headers=KEY).status_code == 200
    assert client.get("/api/keys", headers=USER).status_code == 200
    assert client.get("/api/tags").status_code == 200


def test_a_database_from_before_gets_the_tables(gw_env):
    gw_env.init_db()
    conn = sqlite3.connect(gw_env.DB_PATH)
    conn.executescript("DROP TABLE host_users; DROP TABLE host_groups; DROP TABLE host_user_groups;"
                       "INSERT INTO user_blocks (user_key, blocked, at) VALUES ('u12', 1, 'then');"
                       "PRAGMA user_version = 2")
    gw_env.init_db()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == gw_env.SCHEMA_VERSION == 3
    assert conn.execute("SELECT COUNT(*) FROM host_users").fetchone()[0] == 0
    assert conn.execute("SELECT user_key FROM user_blocks").fetchall() == [("u12",)]
    conn.close()
