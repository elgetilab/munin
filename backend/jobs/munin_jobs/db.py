"""SQLite store (section 2.3). One connection per call, WAL. Writes that
depend on what they read run inside ``tx()`` (BEGIN IMMEDIATE), so the API
and the poller cannot both act on a job between a check and its update.

Two columns beyond the contract's table: ``wait_reason`` (why a queued job
waits, set by dispatch and poll) and ``submit_seq`` (submit order, so queue
positions are stable when two jobs share a whole-second ``submitted_at``)."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

from . import states
from .models import iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, user_key TEXT NOT NULL, user_email TEXT NOT NULL,
  name TEXT NOT NULL, image TEXT NOT NULL, entry TEXT, args TEXT NOT NULL,
  cpus INT, mem_gb INT, gpus INT, time_min INT, notify INT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'page', conversation_id TEXT, rerun_of TEXT,
  state TEXT NOT NULL, reason TEXT, exit_code INT,
  slurm_job_id TEXT, pool_user TEXT, cancel_requested_by TEXT,
  input_bytes INT NOT NULL DEFAULT 0, output_bytes INT,
  cpu_seconds INT, max_rss_mb INT, elapsed_s INT,
  created_at TEXT NOT NULL, submitted_at TEXT, started_at TEXT, ended_at TEXT,
  expires_at TEXT, notified_at TEXT, cancelled_by_admin TEXT,
  wait_reason TEXT, submit_seq INT);
CREATE INDEX IF NOT EXISTS jobs_user ON jobs(user_key, created_at);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE TABLE IF NOT EXISTS job_inputs(job_id TEXT, path TEXT, size INT, PRIMARY KEY (job_id, path));
CREATE TABLE IF NOT EXISTS job_events(id INTEGER PRIMARY KEY, job_id TEXT, at TEXT, from_state TEXT,
  to_state TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id);
CREATE TABLE IF NOT EXISTS pool(user TEXT PRIMARY KEY, uid INT UNIQUE, state TEXT, job_id TEXT, since TEXT,
  note TEXT);
CREATE TABLE IF NOT EXISTS user_settings(user_key TEXT PRIMARY KEY, user_email TEXT,
  paused INT NOT NULL DEFAULT 0, max_active INT, max_gpu_jobs INT, max_cpus INT, max_mem_gb INT,
  max_time_min INT, note TEXT, updated_by TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

JOB_COLUMNS = (
    "id user_key user_email name image entry args cpus mem_gb gpus time_min notify origin conversation_id "
    "rerun_of state reason exit_code slurm_job_id pool_user cancel_requested_by input_bytes output_bytes "
    "cpu_seconds max_rss_mb elapsed_s created_at submitted_at started_at ended_at expires_at notified_at "
    "cancelled_by_admin wait_reason submit_seq"
).split()


class Conflict(Exception):
    """A guarded update found the row changed under it."""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=10000")
        c.execute("PRAGMA foreign_keys=OFF")
        return _Closing(c)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        finally:
            c.close()

    # ── jobs ────────────────────────────────────────────────────────────

    def insert_job(self, c: sqlite3.Connection, row: dict[str, Any]) -> None:
        row = {**row, "args": json.dumps(row.get("args") or [])}
        cols = ",".join(row)
        c.execute(f"INSERT INTO jobs({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))

    def get(self, job_id: str, c: Optional[sqlite3.Connection] = None) -> Optional[dict[str, Any]]:
        if c is None:
            with self.connect() as c2:
                return self.get(job_id, c2)
        r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job(r) if r else None

    def query(self, sql: str, args: tuple = (), c: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
        if c is None:
            with self.connect() as c2:
                return self.query(sql, args, c2)
        return [dict(r) for r in c.execute(sql, args).fetchall()]

    def jobs(self, where: str = "1", args: tuple = (), order: str = "rowid",
             c: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
        if c is None:
            with self.connect() as c2:
                return self.jobs(where, args, order, c2)
        return [_job(r) for r in c.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY {order}", args)]

    def update(self, c: sqlite3.Connection, job_id: str, *, guard: str = "", guard_args: tuple = (),
               **fields: Any) -> None:
        """Plain field update (no state change); ``guard`` is extra SQL the
        row must still match, else Conflict."""
        if "state" in fields:
            raise ValueError("use transition() for state changes")
        if "args" in fields:
            fields["args"] = json.dumps(fields["args"])
        sets = ",".join(f"{k}=?" for k in fields)
        sql = f"UPDATE jobs SET {sets} WHERE id=?" + (f" AND ({guard})" if guard else "")
        cur = c.execute(sql, (*fields.values(), job_id, *guard_args))
        if cur.rowcount != 1:
            raise Conflict(job_id)

    def transition(self, c: sqlite3.Connection, job_id: str, to_state: str, at: datetime, *,
                   expect: Optional[set[str] | frozenset[str]] = None, detail: str = "",
                   **fields: Any) -> dict[str, Any]:
        """The one way to change a job's state: checks states.ALLOWED (and
        ``expect``, the states the caller read), appends a job_events row in
        the same transaction, returns the updated row."""
        r = c.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
        if r is None:
            raise Conflict(job_id)
        cur = r["state"]
        if expect is not None and cur not in expect:
            raise Conflict(f"{job_id}: {cur}")
        states.check(cur, to_state)
        if "args" in fields:
            fields["args"] = json.dumps(fields["args"])
        fields["state"] = to_state
        sets = ",".join(f"{k}=?" for k in fields)
        c.execute(f"UPDATE jobs SET {sets} WHERE id=? AND state=?", (*fields.values(), job_id, cur))
        c.execute("INSERT INTO job_events(job_id, at, from_state, to_state, detail) VALUES (?,?,?,?,?)",
                  (job_id, iso(at), cur, to_state, detail or (fields.get("reason") or "")))
        return self.get(job_id, c)

    def delete_job(self, c: sqlite3.Connection, job_id: str) -> None:
        for t, col in (("jobs", "id"), ("job_inputs", "job_id"), ("job_events", "job_id")):
            c.execute(f"DELETE FROM {t} WHERE {col}=?", (job_id,))

    def events(self, job_id: str) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM job_events WHERE job_id=? ORDER BY id", (job_id,))

    # ── inputs manifest ─────────────────────────────────────────────────

    def inputs(self, job_id: str, c: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
        return self.query("SELECT path, size FROM job_inputs WHERE job_id=? ORDER BY path", (job_id,), c)

    # ── settings ────────────────────────────────────────────────────────

    def setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        rows = self.query("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_setting(self, c: sqlite3.Connection, key: str, value: Optional[str]) -> None:
        if value is None:
            c.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, value))

    def accepting(self) -> bool:
        return self.setting("accepting", "1") == "1"

    def notice(self) -> Optional[str]:
        return self.setting("notice")

    def user_settings(self, user_key: str, c: Optional[sqlite3.Connection] = None) -> Optional[dict[str, Any]]:
        rows = self.query("SELECT * FROM user_settings WHERE user_key=?", (user_key,), c)
        return rows[0] if rows else None


class _Closing:
    """sqlite3.Connection whose ``with`` closes it (the stdlib's commits)."""

    def __init__(self, c: sqlite3.Connection):
        self._c = c

    def __getattr__(self, name: str) -> Any:
        return getattr(self._c, name)

    def __enter__(self) -> sqlite3.Connection:
        return self._c

    def __exit__(self, *exc: Any) -> None:
        self._c.close()


def _job(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["args"] = json.loads(d["args"] or "[]")
    return d
