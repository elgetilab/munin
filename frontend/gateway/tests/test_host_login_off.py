"""Without MUNIN_EMBEDDED the other settings do nothing and the gateway is as
before: the host's headers count for nothing, /host, /paper and the page do not exist.
"""
import sqlite3

import pytest

import host_page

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


def test_the_page_is_not_served(client, gw_env, no_backend, tmp_path, monkeypatch):  # noqa: F811
    """Even with the files in place. Caddy has them in Munin itself."""
    (tmp_path / "chat/assets").mkdir(parents=True)
    (tmp_path / "chat/index.html").write_text("page")
    (tmp_path / "chat/assets/a.js").write_text("js")
    monkeypatch.setattr(host_page, "ROOT", tmp_path)
    assert not [r.path for r in gw_env.app.routes if not r.path.startswith(("/api/", "/v1/", "/munin-code/", "/health", "/openapi.json"))]
    assert gw_env.app.router.redirect_slashes is True
    headers = {**USER, "X-Munin-Host-Token": TOKEN, "X-Munin-Host-User": "ada", "Accept": "text/html"}
    for path in ("/", "/c/x", "/knowledge", "/compute", "/jobs", "/demo", "/demo/demo.json", "/assets/a.js", "/shared/style.css",
                 "/vad/x", "/icons/x", "/auth/me", "/index.html"):
        r = client.get(path, headers=headers)
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), path
        assert set(r.headers) == {"content-length", "content-type"}
    # An address nobody knows here goes to the backend, as any other below /api.
    assert client.get("/api/admin/host-users", headers=headers).status_code == 200
    assert no_backend == ["/api/admin/host-users"]
    r = client.get("/api/chats", headers=headers)
    assert "content-security-policy" not in r.headers and "x-content-type-options" not in r.headers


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
    assert conn.execute("PRAGMA user_version").fetchone()[0] == gw_env.SCHEMA_VERSION == 4
    assert conn.execute("SELECT COUNT(*) FROM host_users").fetchone()[0] == 0
    assert conn.execute("SELECT user_key FROM user_blocks").fetchall() == [("u12",)]
    conn.close()
