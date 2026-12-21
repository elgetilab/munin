"""Admin API access controls: pause, limit override, free tokens, reset."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest

USER = "u7"
ADDRESS = "user7@example.org"
ADMIN = {"X-Munin-User": "u1", "X-Munin-Email": "admin@example.org", "X-Munin-Role": "admin"}
BROWSER = {"X-Munin-User": USER, "X-Munin-Email": ADDRESS}
RAW = "sk-munin-" + "cd" * 16
BEARER = {"Authorization": f"Bearer {RAW}"}


@pytest.fixture
def gw(client, gw_env, monkeypatch):
    """A user with one API key, munin-auth answering for them, a fake backend."""
    conn = gw_env.get_db()
    conn.execute(
        "INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("key_u7", gw_env.hash_key(RAW), RAW[:16], USER, "laptop", "2026-12-01T00:00:00+00:00"))
    conn.commit()
    conn.close()

    async def ask_auth(owner):
        return httpx.Response(200, json={"email": ADDRESS, "name": "User Seven", "role": "user"})

    monkeypatch.setattr(gw_env, "_ask_auth", ask_auth)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "usage": {"total_tokens": 10}})

    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url=gw_env.CLUSTER_TUNNEL, transport=httpx.MockTransport(handler)))
    gw_env.seen = seen
    return gw_env


def _quota(gw, tokens_per_month=1000):
    gw.QUOTAS_PATH.write_text(f"default:\n  tokens_per_month: {tokens_per_month}\n")
    gw.load_quotas()


def _use(gw, tokens, source="api_key", when=None):
    conn = gw.get_db()
    conn.execute(
        "INSERT INTO usage_log (id, user_email, timestamp, source, endpoint, tokens_total) VALUES (?, ?, ?, ?, ?, ?)",
        (f"r{tokens}{source}{when}", USER, (when or datetime.now(timezone.utc)).isoformat(), source,
         "/v1/chat/completions", tokens))
    conn.commit()
    conn.close()


def _chat(client, prefix="/v1"):
    return client.post(f"{prefix}/chat/completions", headers=BEARER,
                       json={"model": "munin", "messages": [{"role": "user", "content": "hi"}]})


# ── disable ─────────────────────────────────────────────────────────────────

def test_disable_blocks_api_and_keeps_keys(client, gw):
    assert _chat(client).status_code == 200
    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"disabled": True, "reason": "abuse"})
    assert r.status_code == 200 and r.json()["disabled"] is True
    assert r.json()["active_keys"] == 1
    assert r.json()["ledger"][0]["kind"] == "disable"

    blocked = {"error": {"code": "api_disabled", "message": "API access paused by an admin."}}
    for resp in (_chat(client), client.get("/v1/models", headers=BEARER),
                 _chat(client, "/api"), client.get("/api/chats", headers=BEARER)):
        assert resp.status_code == 403 and resp.json() == blocked
    # no new keys, no Munin Code connect
    assert client.post("/api/keys", headers=BROWSER, json={"name": "x"}).json() == blocked
    assert client.post("/api/munin-code/connect", headers=BROWSER).status_code == 403
    # browser use of the app is untouched
    assert client.get("/api/chats", headers=BROWSER).status_code == 200
    assert client.get("/api/usage/me", headers=BROWSER).json()["disabled"] is True

    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"disabled": False})
    assert r.json()["disabled"] is False and r.json()["ledger"][0]["kind"] == "enable"
    assert _chat(client).status_code == 200  # the same key works again
    assert client.post("/api/keys", headers=BROWSER, json={"name": "x"}).status_code == 200


def test_disable_refuses_munin_code_redeem(client, gw):
    gw.munin_code._redeem_hits.clear()
    code = client.post("/api/munin-code/connect", headers=BROWSER).json()["code"]
    client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"disabled": True})
    body = {"code": code, "hostname": "box", "platform": "linux-x64"}
    r = client.post("/munin-code/redeem", json=body)
    assert r.status_code == 403 and r.json()["error"]["code"] == "api_disabled"
    client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"disabled": False})
    assert client.post("/munin-code/redeem", json=body).status_code == 200  # code was left unused


# ── limits, grants, reset ───────────────────────────────────────────────────

def test_grant_raises_limit_for_this_month_only(client, gw):
    _quota(gw, 1000)
    _use(gw, 1000)
    assert _chat(client).status_code == 429
    r = client.post(f"/api/admin/api-access/{USER}/grant", headers=ADMIN, json={"tokens": 500, "reason": "deadline"})
    j = r.json()
    assert (j["limit"], j["granted"], j["used"], j["remaining"]) == (1500, 500, 1000, 500)
    assert j["ledger"][0] == {**j["ledger"][0], "kind": "grant", "tokens": 500, "reason": "deadline",
                              "by": "admin@example.org"}
    assert _chat(client).status_code == 200
    me = client.get("/api/usage/me", headers=BROWSER).json()["current_month"]
    assert me["tokens_limit"] == 1500 and me["tokens_granted"] == 500

    # a grant from last month no longer counts
    conn = gw.get_db()
    conn.execute("UPDATE api_grants SET month = '2000-01'")
    conn.commit()
    conn.close()
    assert client.get(f"/api/admin/api-access/{USER}", headers=ADMIN).json()["limit"] == 1000


def test_reset_zeroes_used_without_touching_usage_log(client, gw):
    _quota(gw, 1000)
    _use(gw, 1000)
    _use(gw, 300, source="browser")
    before = sqlite3.connect(gw.DB_PATH).execute(
        "SELECT id, user_email, timestamp, source, tokens_total FROM usage_log ORDER BY id").fetchall()
    assert _chat(client).status_code == 429

    r = client.post(f"/api/admin/api-access/{USER}/reset", headers=ADMIN, json={"reason": "new project"})
    j = r.json()
    assert j["used"] == 0 and j["remaining"] == 1000 and j["reset_at"]
    assert j["ledger"][0]["kind"] == "reset"
    after = sqlite3.connect(gw.DB_PATH).execute(
        "SELECT id, user_email, timestamp, source, tokens_total FROM usage_log ORDER BY id").fetchall()
    assert after == before
    assert client.get("/api/usage/me", headers=BROWSER).json()["current_month"]["tokens_used"] == 0
    assert _chat(client).status_code == 200
    # usage after the reset counts again
    assert client.get(f"/api/admin/api-access/{USER}", headers=ADMIN).json()["used"] == 10


def test_reset_from_last_month_is_ignored(client, gw):
    _quota(gw, 1000)
    _use(gw, 400)
    conn = gw.get_db()
    old = (datetime.now(timezone.utc).replace(day=1) - timedelta(days=3)).isoformat()
    conn.execute("INSERT INTO api_access (user_key, reset_at) VALUES (?, ?)", (USER, old))
    conn.commit()
    conn.close()
    j = client.get(f"/api/admin/api-access/{USER}", headers=ADMIN).json()
    assert j["used"] == 400 and j["reset_at"] is None


def test_limit_override_and_unlimited(client, gw):
    _quota(gw, 1000)
    _use(gw, 1500)
    assert _chat(client).status_code == 429

    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"limit_mode": "custom", "limit": 2000})
    assert (r.json()["limit_mode"], r.json()["limit"]) == ("custom", 2000)
    assert r.json()["ledger"][0]["kind"] == "limit" and r.json()["ledger"][0]["tokens"] == 2000
    assert _chat(client).status_code == 200

    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"limit_mode": "custom", "limit": 100})
    assert _chat(client).status_code == 429

    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"limit_mode": "unlimited"})
    assert r.json()["unlimited"] is True and r.json()["limit"] is None
    assert _chat(client).status_code == 200
    me = client.get("/api/usage/me", headers=BROWSER).json()["current_month"]
    assert me["tokens_limit"] is None and me["unlimited"] is True

    r = client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"limit_mode": "default", "note": " heavy user "})
    assert (r.json()["limit_mode"], r.json()["limit"], r.json()["note"]) == ("default", 1000, "heavy user")
    assert _chat(client).status_code == 429


def test_db_setting_wins_over_quotas_yml(client, gw):
    gw.QUOTAS_PATH.write_text(f"default:\n  tokens_per_month: 1000\noverrides:\n  {ADDRESS}:\n    unlimited: true\n")
    gw.load_quotas()
    _use(gw, 5000)
    assert _chat(client).status_code == 200  # unlimited by quotas.yml
    client.put(f"/api/admin/api-access/{USER}", headers=ADMIN, json={"limit_mode": "custom", "limit": 100})
    assert _chat(client).status_code == 429


def test_bad_input(client, gw):
    url = f"/api/admin/api-access/{USER}"
    assert client.put(url, headers=ADMIN, json={"limit_mode": "custom"}).status_code == 400
    assert client.put(url, headers=ADMIN, json={"limit_mode": "custom", "limit": -5}).status_code == 400
    assert client.put(url, headers=ADMIN, json={"limit_mode": "lots"}).status_code == 400
    assert client.put(url, headers=ADMIN, json={"disabled": "yes"}).status_code == 400
    assert client.post(url + "/grant", headers=ADMIN, json={"tokens": 0}).status_code == 400
    assert client.post(url + "/grant", headers=ADMIN, json={"tokens": "5"}).status_code == 400
    assert client.post(url + "/grant", headers=ADMIN, content=b"nope").status_code == 400


def test_admin_list(client, gw):
    _quota(gw, 1000)
    _use(gw, 250)
    client.put("/api/admin/api-access/u9", headers=ADMIN, json={"disabled": True})
    j = client.get("/api/admin/api-access", headers=ADMIN).json()
    assert j["users"][USER]["used"] == 250 and j["users"][USER]["limit"] == 1000
    assert j["users"]["u9"]["disabled"] is True and j["users"]["u9"]["used"] == 0


# ── admin gate ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,suffix,body", [
    ("get", "", None), ("put", f"/{USER}", {"disabled": True}), ("get", f"/{USER}", None),
    ("post", f"/{USER}/grant", {"tokens": 5}), ("post", f"/{USER}/reset", {}),
])
def test_non_admin_forbidden(client, gw, method, suffix, body):
    url = "/api/admin/api-access" + suffix
    kw = {"json": body} if body is not None else {}
    for headers in (BROWSER, BEARER, {}):
        r = getattr(client, method)(url, headers=headers, **kw)
        assert r.status_code == 403, (headers, r.status_code)
    conn = gw.get_db()
    assert conn.execute("SELECT COUNT(*) FROM api_grants").fetchone()[0] == 0
    conn.close()


# ── the /api/chat/completions loophole ──────────────────────────────────────

def test_api_key_on_api_chat_completions_is_metered(client, gw):
    """api.<domain> proxies every path, so an API key can call
    /api/chat/completions. That used to skip the quota as "browser" traffic."""
    _quota(gw, 1000)
    _use(gw, 1000)
    r = _chat(client, "/api")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert "/api/chat/completions" not in gw.seen
    # the browser is still free on the same path
    _use(gw, 5000, source="browser")
    r = client.post("/api/chat/completions", headers=BROWSER, json={"messages": []})
    assert r.status_code == 200
    # an API-key read of an exempt GET still works under quota
    assert client.get("/api/chats", headers=BEARER).status_code == 200
