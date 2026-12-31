"""Blocked accounts: the gateway's copy of the list, and what it does here.

A block belongs to the account, not to an address, so every address of it is
signed out and refused. Before a correct code nobody may learn of a block.
"""
import re
import sqlite3

import pytest

from tests.conftest import make_user, session_cookie

TOKEN = "gate-token"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
MESSAGE = "Your access has been blocked by an admin."


@pytest.fixture(autouse=True)
def _env(auth_env, monkeypatch):
    async def _no_mail(msg, **kw):
        pass

    monkeypatch.setattr(auth_env, "KB_GATE_TOKEN", TOKEN)
    monkeypatch.setattr(auth_env.aiosmtplib, "send", _no_mail)


def _put(client, key, blocked=True, headers=BEARER):
    return client.put(f"/internal/user-blocks/{key}", json={"blocked": blocked}, headers=headers)


def _blocked(client):
    return client.get("/internal/user-blocks", headers=BEARER).json()["blocked"]


def _alias(auth_env, user_id, email):
    conn = auth_env.get_db()
    auth_env._attach_email(conn, user_id, email, is_primary=False)
    conn.commit()
    conn.close()


def _session_rows(auth_env):
    conn = auth_env.get_db()
    rows = [r["email"] for r in conn.execute("SELECT email FROM sessions ORDER BY email")]
    conn.close()
    return rows


def _insert_session(auth_env, email):
    """A session that slipped in beside a block, past create_session's check."""
    conn = auth_env.get_db()
    conn.execute("INSERT INTO sessions VALUES ('raced', ?, 'Kim', '2026-01-01', '2999-01-01')",
                 (email,))
    conn.commit()
    conn.close()
    return {"munin_session": auth_env.signer.sign("raced").decode()}


def _login(client, auth_env, email, code=None):
    client.post("/login", data={"email": email}, follow_redirects=False)
    return client.post("/verify", follow_redirects=False,
                       data={"email": email, "code": code or auth_env.otp_store[email]["code"]})


# ── The internal routes ──────────────────────────────────────────────────────

@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN},
    {"Authorization": "Bearer "}, {"Authorization": b"Bearer gate-tok\xe9n"},
])
def test_wrong_token_is_refused(client, headers):
    assert client.get("/internal/user-blocks", headers=headers).status_code == 401
    assert _put(client, "u1", headers=headers).status_code == 401
    assert _blocked(client) == []


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer "}, BEARER])
def test_unset_token_closes_the_routes(client, auth_env, monkeypatch, headers):
    monkeypatch.setattr(auth_env, "KB_GATE_TOKEN", "")
    assert client.get("/internal/user-blocks", headers=headers).status_code == 401
    assert _put(client, "u1", headers=headers).status_code == 401


def test_admin_cookie_does_not_open_them(client, auth_env):
    make_user(auth_env, "admin@example.org", "Admin", role="admin")
    client.cookies.set("munin_session", session_cookie(auth_env, "admin@example.org"))
    assert client.get("/admin/users").status_code == 200
    assert client.get("/internal/user-blocks").status_code == 401
    assert _put(client, "u1", headers={}).status_code == 401


def test_put_is_idempotent_both_ways(client):
    for _ in range(2):
        r = _put(client, "u12")
        assert r.status_code == 200
        assert (r.json()["user_key"], r.json()["blocked"]) == ("u12", True)
        assert _blocked(client) == ["u12"]
    for _ in range(2):
        r = _put(client, "u12", False)
        assert (r.status_code, r.json()["blocked"]) == (200, False)
        assert _blocked(client) == []


@pytest.mark.parametrize("key", ["h-abc.d_e", "u99999999999999999999999"])
def test_keys_of_other_forms_and_unknown_accounts_are_stored(client, key):
    assert _put(client, key).status_code == 200
    assert _blocked(client) == [key]


@pytest.mark.parametrize("key", ["U12", "u12%0A", "u%2012", "a" * 129])
def test_bad_keys_are_refused(client, key):
    assert _put(client, key).status_code == 400
    assert _blocked(client) == []


@pytest.mark.parametrize("body", [b"", b"no json", b"[]", b"{}", b'{"blocked": 1}',
                                  b'{"blocked": "false"}', b'{"blocked": null}'])
def test_bad_bodies_change_nothing(client, body):
    _put(client, "u12")
    r = client.put("/internal/user-blocks/u12", content=body, headers=BEARER)
    assert r.status_code == 400
    assert _blocked(client) == ["u12"]


def test_block_survives_a_restart(client, auth_env):
    _put(client, "u12")
    auth_env.init_db()
    assert _blocked(client) == ["u12"]


# ── Sessions ─────────────────────────────────────────────────────────────────

def test_block_ends_the_sessions_of_every_address_and_nobody_elses(client, auth_env):
    kim = make_user(auth_env, "kim@example.org", "Kim")
    _alias(auth_env, kim, "kim@alias.org")
    make_user(auth_env, "otto@example.org", "Otto")
    for email in ("kim@example.org", "kim@example.org", "kim@alias.org", "otto@example.org"):
        session_cookie(auth_env, email)
    assert _put(client, f"u{kim}").json()["sessions_ended"] == 3
    assert _session_rows(auth_env) == ["otto@example.org"]


@pytest.mark.parametrize("login", ["kim@example.org", "kim@alias.org"])
def test_a_session_made_in_the_same_moment_is_refused(client, auth_env, login):
    kim = make_user(auth_env, "kim@example.org", "Kim")
    _alias(auth_env, kim, "kim@alias.org")
    _put(client, f"u{kim}")
    cookies = _insert_session(auth_env, login)
    assert client.get("/auth/check", cookies=cookies).status_code == 401
    # The repeat the gateway sends clears it out for good.
    assert _put(client, f"u{kim}").json()["sessions_ended"] == 1


def test_no_block_can_fall_between_the_check_and_the_new_session(client, auth_env, monkeypatch):
    make_user(auth_env, "kim@example.org", "Kim")
    real, seen = auth_env._is_blocked, []

    def check(conn, key):
        other = sqlite3.connect(str(auth_env.DB_PATH), timeout=0)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO user_blocks VALUES (?, '')", (key,))
        other.close()
        seen.append(key)
        return real(conn, key)

    monkeypatch.setattr(auth_env, "_is_blocked", check)
    assert auth_env.create_session("kim@example.org", "Kim")
    assert len(seen) == 1


def test_the_holder_of_an_ended_session_learns_why_and_nobody_else(client, auth_env):
    """The open chat page asks /auth/me when its requests fail."""
    kim = make_user(auth_env, "kim@example.org", "Kim")
    make_user(auth_env, "otto@example.org", "Otto")
    mine, theirs = ({"munin_session": session_cookie(auth_env, f"{n}@example.org")} for n in ("kim", "otto"))
    out = {"munin_session": session_cookie(auth_env, "kim@example.org")}
    old = {"munin_session": session_cookie(auth_env, "kim@example.org")}
    conn = auth_env.get_db()
    conn.execute("UPDATE sessions SET expires_at = '2020-01-01T00:00:00+00:00' WHERE token = ?",
                 (auth_env.signer.unsign(old["munin_session"]).decode(),))
    conn.commit()
    conn.close()
    client.post("/logout", cookies=out)

    def me(cookies):
        client.cookies.clear()
        return client.get("/auth/me", cookies=cookies)

    for _ in range(2):      # the gateway may send a block twice
        _put(client, f"u{kim}")
        r = me(mine)
        assert (r.status_code, r.json()) == (403, {"error": {"code": "user_blocked", "message": MESSAGE}})
    assert client.get("/auth/check", cookies=mine).status_code == 401
    assert me(theirs).status_code == 200
    for other in ({}, out, old, {"munin_session": "forged"},
                  {"munin_session": "x" + mine["munin_session"]}):
        assert me(other).status_code == 401, other
    _put(client, f"u{kim}", False)
    assert me(mine).status_code == 401
    # Blocked again: that session ended with the first block, not with this one.
    _put(client, f"u{kim}")
    assert me(mine).status_code == 401


def test_logging_out_forgets_an_ended_session(client, auth_env):
    kim = make_user(auth_env, "kim@example.org", "Kim")
    mine = {"munin_session": session_cookie(auth_env, "kim@example.org")}
    _put(client, f"u{kim}")
    client.post("/logout", cookies=mine)
    client.cookies.clear()
    assert client.get("/auth/me", cookies=mine).status_code == 401


# Routes that work without a session. A new route is tested as closed unless
# it is added here.
PUBLIC = {"/login", "/verify", "/verify/status", "/logout", "/health", "/openapi.json",
          "/internal/user-blocks", "/internal/user-blocks/{key}"}


def test_every_other_route_refuses_a_blocked_admin(client, auth_env):
    uid = make_user(auth_env, "kim@example.org", "Kim", role="admin")
    cookies = _insert_session(auth_env, "kim@example.org")
    assert client.get("/admin/users", cookies=cookies).status_code == 200
    _put(client, f"u{uid}")
    cookies = _insert_session(auth_env, "kim@example.org")

    tried = 0
    for route in auth_env.app.routes:
        if route.path in PUBLIC:
            continue
        path = route.path.replace("{user_id}", str(uid))
        path = re.sub(r"\{\w+\}", "x", path)
        for method in route.methods - {"HEAD", "OPTIONS"}:
            r = client.request(method, path, cookies=cookies, json={})
            # The one that says why, and nothing else.
            expected = 403 if (method, path) == ("GET", "/auth/me") else 401
            assert r.status_code == expected, (method, path, r.status_code)
            tried += 1
    assert tried > 20


# ── Login ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("login", ["kim@example.org", "kim@alias.org"])
def test_login_says_blocked_only_after_the_right_code(client, auth_env, monkeypatch, login):
    # One fixed code, so the pages can be compared byte for byte.
    monkeypatch.setattr(auth_env.secrets, "randbelow", lambda n: 111111)
    monkeypatch.setattr(auth_env.secrets, "token_urlsafe", lambda n=32: "fixed")
    kim = make_user(auth_env, "kim@example.org", "Kim")
    _alias(auth_env, kim, "kim@alias.org")

    def before_the_code():
        auth_env.otp_store.clear()
        auth_env.rate_send.clear()
        auth_env.rate_verify.clear()
        first = client.post("/login", data={"email": login}, follow_redirects=False)
        page = client.get(first.headers["location"])
        wrong = client.post("/verify", data={"email": login, "code": "222222"})
        return [(r.status_code, r.headers.get("location"), r.text) for r in (first, page, wrong)]

    open_account = before_the_code()
    _put(client, f"u{kim}")
    assert before_the_code() == open_account

    r = client.post("/verify", data={"email": login, "code": "111111"}, follow_redirects=False)
    assert r.status_code == 403
    assert MESSAGE in r.text
    assert "<form" not in r.text and "<script>\n" not in r.text
    assert "set-cookie" not in r.headers
    assert _session_rows(auth_env) == []


def test_unblock_lets_the_user_sign_in_again_but_revives_nothing(client, auth_env):
    kim = make_user(auth_env, "kim@example.org", "Kim")
    old = {"munin_session": session_cookie(auth_env, "kim@example.org")}
    _put(client, f"u{kim}")
    assert _login(client, auth_env, "kim@example.org").status_code == 403
    _put(client, f"u{kim}", False)
    assert client.get("/auth/check", cookies=old).status_code == 401
    r = _login(client, auth_env, "kim@example.org")
    assert r.status_code == 303 and "munin_session=" in r.headers["set-cookie"]


# ── Addresses that move, and deleted accounts ────────────────────────────────

def test_an_address_added_to_a_blocked_account_is_refused_too(client, auth_env):
    kim = make_user(auth_env, "kim@example.org", "Kim")
    _put(client, f"u{kim}")
    _alias(auth_env, kim, "kim@new.org")
    assert _login(client, auth_env, "kim@new.org").status_code == 403


def test_merged_account_follows_the_account_that_has_the_address_now(client, auth_env):
    """A merge deletes one account and gives its address to the other."""
    make_user(auth_env, "admin@example.org", "Admin", role="admin")
    admin = {"munin_session": session_cookie(auth_env, "admin@example.org")}
    old = make_user(auth_env, "kim@old.org", "Kim")
    kept = make_user(auth_env, "kim@example.org", "Kim")
    _put(client, f"u{old}")
    assert client.delete(f"/admin/users/{old}", cookies=admin).status_code == 204
    assert client.post(f"/admin/users/{kept}/emails", json={"email": "kim@old.org"},
                       cookies=admin).status_code == 201
    assert _login(client, auth_env, "kim@old.org").status_code == 303
    _put(client, f"u{kept}")
    assert "kim@old.org" not in _session_rows(auth_env)
    assert _login(client, auth_env, "kim@old.org").status_code == 403


def test_deleting_a_blocked_account_keeps_the_row_and_can_be_unblocked(client, auth_env):
    make_user(auth_env, "admin@example.org", "Admin", role="admin")
    admin = {"munin_session": session_cookie(auth_env, "admin@example.org")}
    kim = make_user(auth_env, "kim@example.org", "Kim")
    _put(client, f"u{kim}")
    assert client.delete(f"/admin/users/{kim}", cookies=admin).status_code == 204
    # The gateway still lists it: dropping it here would be sent again for ever.
    assert _blocked(client) == [f"u{kim}"]
    assert _put(client, f"u{kim}").status_code == 200
    # A new account never gets the old id, so the row hits nobody.
    new = make_user(auth_env, "new@example.org", "New")
    assert f"u{new}" not in _blocked(client)
    assert _put(client, f"u{kim}", False).status_code == 200
    assert _blocked(client) == []


# ── What a block must not change ─────────────────────────────────────────────

def test_check_role_is_the_same_for_a_blocked_account(client, auth_env):
    kim = make_user(auth_env, "kim@example.org", "Kim", role="admin")

    def role():
        r = client.get("/admin/check-role", params={"email": f"u{kim}"}, headers=BEARER)
        return r.status_code, r.json()

    before = role()
    _put(client, f"u{kim}")
    assert role() == before
    assert before[0] == 200 and before[1]["name"] == "Kim"


def test_a_blocked_admin_does_not_count_as_the_last_one(client, auth_env):
    ann = make_user(auth_env, "ann@example.org", "Ann", role="admin")
    bob = make_user(auth_env, "bob@example.org", "Bob", role="admin")
    cookies = {"munin_session": session_cookie(auth_env, "ann@example.org")}
    _put(client, f"u{bob}")
    # Nobody could lift the block any more.
    r = client.patch(f"/admin/users/{ann}", json={"role": "user"}, cookies=cookies)
    assert r.status_code == 409
    # The blocked one can still be demoted and deleted.
    r = client.patch(f"/admin/users/{bob}", json={"role": "user"}, cookies=cookies)
    assert r.status_code == 200
    assert client.delete(f"/admin/users/{bob}", cookies=cookies).status_code == 204
