"""A deleted account's id is never given to a new one: chats, documents and
API keys all hang on "u<id>", so a reused id would hand them over."""
import sqlite3

import pytest

from tests.conftest import make_user, session_cookie


def _delete(auth_env, user_id):
    conn = auth_env.get_db()
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()


def test_newest_account_deleted_then_new_one_created(auth_env):
    auth_env.init_db()
    make_user(auth_env, "a@example.org", "A")
    old = make_user(auth_env, "b@example.org", "B")
    _delete(auth_env, old)
    assert make_user(auth_env, "c@example.org", "C") > old


def test_all_accounts_deleted(auth_env):
    auth_env.init_db()
    old = [make_user(auth_env, f"{n}@example.org", n) for n in "abc"]
    for i in old:
        _delete(auth_env, i)
    assert make_user(auth_env, "d@example.org", "D") > max(old)


def test_delete_through_the_admin_endpoint(auth_env, client):
    make_user(auth_env, "admin@example.org", "Admin", role="admin")
    old = make_user(auth_env, "b@example.org", "B")
    cookies = {"munin_session": session_cookie(auth_env, "admin@example.org")}
    assert client.delete(f"/admin/users/{old}", cookies=cookies).status_code == 204
    r = client.post("/admin/users", cookies=cookies, json={
        "first_name": "C", "role": "user", "emails": ["b@example.org"],
        "email": "b@example.org"})
    assert r.status_code in (200, 201), r.text
    assert auth_env.lookup_user("b@example.org")["id"] > old


def test_explicit_retired_id_is_refused(auth_env):
    auth_env.init_db()
    old = make_user(auth_env, "a@example.org", "A")
    _delete(auth_env, old)
    conn = auth_env.get_db()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO users (id, first_name, role, created_at, updated_at) "
            "VALUES (?, 'X', 'user', '', '')", (old,))
    conn.close()


def test_existing_install_skips_a_block_once(auth_env):
    auth_env.init_db()
    top = make_user(auth_env, "a@example.org", "A")
    assert auth_env.migrate_retired_user_ids_v1()["reserved_up_to"] == top + auth_env.RETIRED_ID_GAP
    new = make_user(auth_env, "b@example.org", "B")
    assert new == top + auth_env.RETIRED_ID_GAP + 1
    assert auth_env.migrate_retired_user_ids_v1()["already_run"] is True
    assert make_user(auth_env, "c@example.org", "C") == new + 1


def test_fresh_install_starts_at_one(auth_env):
    auth_env.init_db()
    assert auth_env.migrate_retired_user_ids_v1()["reserved_up_to"] is None
    assert make_user(auth_env, "a@example.org", "A") == 1
