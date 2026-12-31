"""Every group has a number that is never given twice, and check-role names a user's groups by it."""
import sqlite3

import pytest

from tests.conftest import make_user


def _sql(auth_env, statement, *values):
    conn = auth_env.get_db()
    try:
        rows = conn.execute(statement, values).fetchall()
        conn.commit()
        return [tuple(r) for r in rows]
    finally:
        conn.close()


def _group(auth_env, slug):
    _sql(auth_env, "INSERT INTO groups (slug, display_name, created_at, updated_at) "
                   "VALUES (?, ?, '2026-01-01', '2026-01-01')", slug, slug.upper())


def _numbers(auth_env):
    return dict(_sql(auth_env, "SELECT slug, id FROM group_ids"))


def _ask(client, auth_env, monkeypatch, user):
    monkeypatch.setattr(auth_env, "KB_GATE_TOKEN", "k-tok")
    return client.get("/admin/check-role", params={"email": user}, headers={"Authorization": "Bearer k-tok"})


def test_a_new_group_with_an_old_slug_gets_a_new_number(client, auth_env):
    _group(auth_env, "one")
    _group(auth_env, "two")
    before = _numbers(auth_env)
    _sql(auth_env, "DELETE FROM groups WHERE slug = 'two'")     # the highest number: SQLite would give it again
    auth_env.init_db()
    _group(auth_env, "two")
    after = _numbers(auth_env)
    assert after["one"] == before["one"]
    assert after["two"] > max(before.values())
    _sql(auth_env, "DELETE FROM groups")
    _group(auth_env, "three")
    assert _numbers(auth_env) == {"three": after["two"] + 1}


def test_groups_from_before_get_a_number_once(client, auth_env):
    _group(auth_env, "one")
    _group(auth_env, "two")
    for name in ("number_group", "retire_group_number", "renamed_group_keeps_number"):
        _sql(auth_env, f"DROP TRIGGER {name}")
    _sql(auth_env, "DROP TABLE group_ids")
    auth_env.init_db()
    first = _numbers(auth_env)
    assert set(first) == {"one", "two"} and len(set(first.values())) == 2
    auth_env.init_db()
    assert _numbers(auth_env) == first


def test_a_renamed_group_keeps_its_number(client, auth_env):
    _group(auth_env, "one")
    number = _numbers(auth_env)["one"]
    _sql(auth_env, "UPDATE groups SET slug = 'uno' WHERE slug = 'one'")
    assert _numbers(auth_env) == {"uno": number}


def test_a_group_that_was_refused_takes_no_place(client, auth_env):
    _group(auth_env, "one")
    with pytest.raises(sqlite3.IntegrityError):
        _group(auth_env, "one")
    _sql(auth_env, "INSERT OR IGNORE INTO groups (slug, display_name, created_at, updated_at) "
                   "VALUES ('one', 'x', 'x', 'x')")
    assert list(_numbers(auth_env)) == ["one"]


def test_check_role_names_all_groups(client, auth_env, monkeypatch):
    for slug in ("one", "two", "three"):
        _group(auth_env, slug)
    ann = make_user(auth_env, "ann@example.org", "Ann", group="one")
    make_user(auth_env, "ben@example.org", "Ben")
    _sql(auth_env, "INSERT OR IGNORE INTO group_members (group_slug, user_id, added_at) VALUES ('three', ?, 'x')", ann)
    numbers = _numbers(auth_env)
    want = [{"key": f"g{numbers[s]}", "slug": s, "name": s.upper()} for s in ("one", "three")]
    for asked in (f"u{ann}", "ann@example.org"):
        body = _ask(client, auth_env, monkeypatch, asked).json()
        assert (body["user"], body["group"], body["groups"]) == (f"u{ann}", "one", want)
    assert _ask(client, auth_env, monkeypatch, "ben@example.org").json()["groups"] == []
    assert _ask(client, auth_env, monkeypatch, "u999").status_code == 404
    _sql(auth_env, "DELETE FROM group_members WHERE user_id = ?", ann)
    assert _ask(client, auth_env, monkeypatch, f"u{ann}").json()["groups"] == []
