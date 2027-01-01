"""
munin-auth: Email OTP authentication service for the Munin platform.

Endpoints:
    GET   /login       Login page (enter email)
    POST  /login       Submit email, look up user in DB, send OTP
    GET   /verify      OTP entry page
    GET   /verify/status  Progress of one login mail, by its unguessable send id
    POST  /verify      Verify OTP, set session cookie, redirect
    GET   /auth/check  Caddy forward-auth: 200 + headers or 401
    GET   /auth/me     Current user info (JSON: email, name)
    PATCH /auth/me     Update display name (JSON body: {name})
    POST  /logout      Clear session cookie
    GET   /health      Health check
    GET   /internal/user-blocks        Blocked accounts (gateway only, KB_GATE_TOKEN)
    PUT   /internal/user-blocks/{key}  Block or unblock one (gateway only)

User identity model:
    users           one row per person (name, role, research_group, username)
    user_emails     one row per email; many emails can point at the same user
                    (is_primary flags the canonical email for display)
    groups          first-class research groups (slug + display_name)
    group_ids       a number per group that is never given twice
    user_blocks     accounts an admin has blocked, by user key. A copy: the
                    gateway holds the truth and keeps this table in step
    blocked_sessions
                    sessions a block has ended, to tell their holder why

The legacy whitelist.csv is treated as a *seed*. On startup, any rows
in the CSV whose email is not yet present in user_emails are imported
(additive only, never deletes). After first boot the database is the
authoritative source; the CSV remains as a backup / manual-edit path.
"""

import html
import asyncio
import csv
import logging
import os
import re
import secrets
import signal
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

import aiosmtplib
from fastapi import BackgroundTasks, FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from itsdangerous import TimestampSigner, BadSignature
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

from product import PRODUCT, head_html

# ── Configuration ────────────────────────────────────────────────────────────

SECRET_KEY = os.environ["SECRET_KEY"]
# Where this instance lives. Compose requires MUNIN_DOMAIN; the session cookie,
# the CORS origins, the post-login fallback and the default sender/support
# addresses all derive from it. Until 2026-10 each was a muninai.org literal.
MUNIN_DOMAIN = os.environ.get("MUNIN_DOMAIN", "").strip()
SITE_URL = (os.environ.get("MUNIN_SITE_URL", "").strip().rstrip("/")
            or (f"https://{MUNIN_DOMAIN}" if MUNIN_DOMAIN else ""))

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_SENDER = (os.environ.get("SMTP_SENDER")
               or (f"noreply@{MUNIN_DOMAIN}" if MUNIN_DOMAIN else ""))
SUPPORT_EMAIL = (os.environ.get("SUPPORT_EMAIL")
                 or (f"support@{MUNIN_DOMAIN}" if MUNIN_DOMAIN else ""))
# The relay (GoDaddy's smtpout.secureserver.net:587) occasionally stalls on
# connect: production logs showed 1 slow connect timeout in about 32 attempts.
# That attempt costs up to SMTP_TIMEOUT, and a retry normally gets through.
SMTP_MAX_ATTEMPTS = int(os.environ.get("SMTP_MAX_ATTEMPTS", "4"))
SMTP_RETRY_BASE_DELAY = float(os.environ.get("SMTP_RETRY_BASE_DELAY", "0.5"))
SMTP_TIMEOUT = float(os.environ.get("SMTP_TIMEOUT", "20"))

# Development / demo login. When on, the OTP is written to the service log
# instead of being emailed, and SMTP is not contacted at all.
#
# Why this exists: OTP delivery was SMTP-only, so bringing Munin up on a fresh
# machine required working mail credentials before you could log in even once.
# That made "clone it and try it" impossible without a mail relay, which is a
# hard stop for anyone evaluating the system.
#
# It is OFF by default and announces itself loudly at startup, because leaving
# it on in a real deployment means anyone who can read the logs can log in as
# anyone on the whitelist.
DEV_ECHO_OTP = os.environ.get("AUTH_DEV_ECHO_OTP", "").strip().lower() in (
    "1", "true", "yes", "on")
SESSION_MAX_AGE = int(os.environ.get("SESSION_MAX_AGE", "2592000"))  # 30 days
OTP_EXPIRY = int(os.environ.get("OTP_EXPIRY", "600"))  # 10 minutes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("munin-auth")
# Unset: `.<MUNIN_DOMAIN>`, so one login covers every subdomain. Set but empty:
# a host-only cookie, which is what a single host on localhost needs.
_cookie_domain = os.environ.get("COOKIE_DOMAIN")
if _cookie_domain is None:
    _cookie_domain = f".{MUNIN_DOMAIN}" if MUNIN_DOMAIN else ""
COOKIE_DOMAIN = _cookie_domain.strip() or None
WHITELIST_PATH = Path(os.environ.get("WHITELIST_PATH", "/data/whitelist.csv"))
CONTRIBUTORS_PATH = Path(os.environ.get("CONTRIBUTORS_PATH", "/data/contributors.yml"))
CONTRIBUTORS_SYNC_TOKEN = os.environ.get("CONTRIBUTORS_SYNC_TOKEN", "")
# P1 #11 commit 4: token the tusd hook-service uses to check a user's
# KB-contribution eligibility on every pre-create. Same shape as
# CONTRIBUTORS_SYNC_TOKEN but scoped to a different caller.
KB_GATE_TOKEN = os.environ.get("KB_GATE_TOKEN", "")
DB_PATH = Path(os.environ.get("DB_PATH", "/data/db/sessions.db"))

def is_own_url(url: str | None) -> bool:
    """True for an absolute http(s) URL on this instance: MUNIN_DOMAIN or one
    of its subdomains, or the host SITE_URL names. Anything else is refused as
    a post-login redirect, which used to accept any URL starting with "http"
    (an open redirect)."""
    if not url:
        return False
    try:
        u = urlparse(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not host:
        return False
    own = {MUNIN_DOMAIN.lower()} if MUNIN_DOMAIN else set()
    if SITE_URL:
        own.add((urlparse(SITE_URL).hostname or "").lower())
    own.discard("")
    return any(host == d or host.endswith("." + d) for d in own)


# ── App Setup ────────────────────────────────────────────────────────────────

app = FastAPI(docs_url=None, redoc_url=None)

from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        f"https://{h}{MUNIN_DOMAIN}" for h in
        ("", "chat.", "search.", "docs.", "upload.")
    ] if MUNIN_DOMAIN else [],
    allow_credentials=True,
    allow_methods=["GET", "PATCH", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)

signer = TimestampSigner(SECRET_KEY)
# Resolve templates relative to THIS FILE, not the working directory. The
# container's WORKDIR made a bare "templates" work in production, but it made
# every caller cwd-dependent: rendering worked when run from frontend/auth and
# raised TemplateNotFound from anywhere else, which is how it surfaced in CI
# (pytest runs from the repo root).
templates = Environment(
    loader=FileSystemLoader(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "templates")),
    autoescape=True,
)
# Templates link back to the instance's landing page and load its logo.
templates.globals["site_url"] = SITE_URL
templates.globals["product"] = PRODUCT
templates.globals["brand_head"] = Markup(head_html(PRODUCT))
# Sign-in pages and the login email name these.
templates.globals["support_email"] = SUPPORT_EMAIL
templates.globals["sender_address"] = parseaddr(SMTP_SENDER)[1]
templates.globals["expiry_minutes"] = OTP_EXPIRY // 60

# In-memory stores (transient state only — user data lives in SQLite)
otp_store: dict[str, dict] = {}  # email -> {code, expires, attempts, sends}
rate_send: dict[str, list[float]] = {}  # email -> [timestamps]
rate_verify: dict[str, list[float]] = {}  # email -> [timestamps]
rate_support: dict[str, list[float]] = {}  # email -> [timestamps]
send_status: dict[str, dict] = {}  # send id -> {state, created}


def _handle_sighup(*_):
    # Re-run the additive CSV seed. Existing DB rows are not touched;
    # only rows whose email is absent from user_emails are imported.
    seed_users_from_whitelist()


signal.signal(signal.SIGHUP, _handle_sighup)


# ── Database ─────────────────────────────────────────────────────────────────

def get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    # Enable FK enforcement so user_emails rows cascade-delete with users.
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS display_names (
            email TEXT PRIMARY KEY,
            name TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_profiles (
            email TEXT PRIMARY KEY,
            full_name TEXT,
            nickname TEXT,
            avatar TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            first_name TEXT NOT NULL,
            last_name TEXT,
            role TEXT NOT NULL CHECK(role IN ('user', 'group_leader', 'admin')),
            research_group TEXT REFERENCES groups(slug) ON DELETE SET NULL,
            username TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_emails (
            email TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            is_primary INTEGER NOT NULL DEFAULT 0,
            added_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_emails_user ON user_emails(user_id)")
    # The address a user's data was stored under before the numeric key
    # (see migrate_user_key_v1). Kept as a record; nothing keys on it.
    if not _column_exists(conn, "users", "identity_email"):
        conn.execute("ALTER TABLE users ADD COLUMN identity_email TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS groups (
            slug TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # Ids of deleted accounts. Data everywhere is keyed "u<id>", and SQLite
    # hands the highest id out again once its row is gone, so a new account
    # could take over a deleted one's data. The trigger records every deletion,
    # whichever code path (or operator) runs it; _insert_user counts past them.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS retired_user_ids (
            id INTEGER PRIMARY KEY,
            retired_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS retire_user_id AFTER DELETE ON users
        BEGIN
            INSERT OR IGNORE INTO retired_user_ids (id, retired_at)
            VALUES (OLD.id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS refuse_retired_user_id BEFORE INSERT ON users
        WHEN EXISTS (SELECT 1 FROM retired_user_ids WHERE id = NEW.id)
        BEGIN
            SELECT RAISE(ABORT, 'user id belonged to a deleted account');
        END
    """)
    # A number for every group. Rights on shared documents name it ("g3"), not
    # the slug: a deleted group's slug can be used again, and the new group would
    # inherit them. AUTOINCREMENT never gives a number twice. Triggers keep the
    # table, so every code path and an older version of this service do too.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS group_ids (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE
        )
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS number_group AFTER INSERT ON groups
        BEGIN
            INSERT INTO group_ids (slug) VALUES (NEW.slug);
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS retire_group_number AFTER DELETE ON groups
        BEGIN
            DELETE FROM group_ids WHERE slug = OLD.slug;
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS renamed_group_keeps_number AFTER UPDATE OF slug ON groups
        BEGIN
            UPDATE group_ids SET slug = NEW.slug WHERE slug = OLD.slug;
        END
    """)
    conn.execute("INSERT INTO group_ids (slug) SELECT slug FROM groups "
                 "WHERE slug NOT IN (SELECT slug FROM group_ids) ORDER BY created_at, slug")
    # Many-to-many membership. A user can belong to several groups;
    # users.research_group remains the *primary* group (single-valued
    # attribution: X-Munin-Group, contributors.yaml). This table is the
    # source of truth for the full membership list.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS group_members (
            group_slug TEXT NOT NULL REFERENCES groups(slug) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            added_at TEXT NOT NULL,
            PRIMARY KEY (group_slug, user_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_group_members_user ON group_members(user_id)")
    # Copy of the gateway's list of blocked accounts. No foreign key and no
    # cleanup when an account is deleted: the gateway still lists it, and would
    # only send it again. Ids are never reused, so a leftover row hits nobody.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_blocks (
            user_key TEXT PRIMARY KEY,
            blocked_at TEXT NOT NULL
        )
    """)
    # Sessions a block has ended. They open nothing. /auth/me tells their
    # holder, who had proven the address, why the open page stopped working.
    # Not a mark in `sessions`: after a rollback older code would take a marked
    # row for a valid session.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS blocked_sessions (
            token TEXT PRIMARY KEY,
            user_key TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            name TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def _migration_applied(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = ?", (name,)
    ).fetchone() is not None


def _mark_migration(conn: sqlite3.Connection, name: str):
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES (?, ?)",
        (name, datetime.now(timezone.utc).isoformat()),
    )


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r["name"] == column for r in rows)


def migrate_split_name_v1() -> dict:
    """One-shot split of users.name into users.first_name + users.last_name.

    Reason: the original schema stored a single `name` field per user.
    The admin panel and the chat header both needed two fields once
    multiple institutes joined; one field reads ambiguously across
    cultures and surname collisions. This migration:

      1. Adds first_name + last_name columns (NULLable so the ALTER
         doesn't reject existing rows; tightened to NOT NULL on
         first_name by app-level validation).
      2. Backfills first_name + last_name from the existing single
         `name` by splitting on the first whitespace token.
      3. Overlays the new whitelist.csv (email, first_name,
         last_name, role) on top -- whitelist wins for any user whose
         primary email is present, since the user judged the
         whitelist a more reliable source than the post-merge DB
         (only one row was created via the admin panel; everything
         else came from the same seed). The overwrite is logged so
         the one admin-panel entry can be spot-checked afterward.
      4. Drops the old `name` column (SQLite >= 3.35).

    Gated by schema_migrations.name = 'split_name_v1'.

    Returns a small summary dict for logging on startup.
    """
    summary = {
        "already_run": False,
        "rows_backfilled": 0,
        "rows_overwritten_from_whitelist": 0,
        "rows_missing_from_whitelist": 0,
        "name_column_dropped": False,
    }
    conn = get_db()
    try:
        if _migration_applied(conn, "split_name_v1"):
            summary["already_run"] = True
            return summary

        # ── Step 1: add the two new columns if absent.
        if not _column_exists(conn, "users", "first_name"):
            conn.execute("ALTER TABLE users ADD COLUMN first_name TEXT")
        if not _column_exists(conn, "users", "last_name"):
            conn.execute("ALTER TABLE users ADD COLUMN last_name TEXT")

        # ── Step 2: split existing `name` on first whitespace.
        if _column_exists(conn, "users", "name"):
            rows = conn.execute(
                "SELECT id, name FROM users WHERE first_name IS NULL OR first_name = ''"
            ).fetchall()
            for r in rows:
                raw = (r["name"] or "").strip()
                if not raw:
                    continue
                first, _, last = raw.partition(" ")
                conn.execute(
                    "UPDATE users SET first_name = ?, last_name = ? WHERE id = ?",
                    (first.strip(), last.strip() or None, r["id"]),
                )
                summary["rows_backfilled"] += 1

        # ── Step 3: overlay new-shape whitelist (whitelist wins).
        if WHITELIST_PATH.exists():
            with open(WHITELIST_PATH, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    email = (row.get("email") or "").strip().lower()
                    first = (row.get("first_name") or "").strip()
                    last = (row.get("last_name") or "").strip() or None
                    if not email or not first:
                        continue
                    user_row = conn.execute(
                        "SELECT u.id FROM users u "
                        "JOIN user_emails ue ON ue.user_id = u.id "
                        "WHERE ue.email = ?",
                        (email,),
                    ).fetchone()
                    if user_row:
                        conn.execute(
                            "UPDATE users SET first_name = ?, last_name = ?, "
                            "updated_at = ? WHERE id = ?",
                            (first, last, datetime.now(timezone.utc).isoformat(),
                             user_row["id"]),
                        )
                        summary["rows_overwritten_from_whitelist"] += 1
                    else:
                        summary["rows_missing_from_whitelist"] += 1

        # ── Step 4: drop the old name column. SQLite added DROP COLUMN
        # support in 3.35 (2021-03). The retrieval container's Python
        # ships 3.40+, but we guard with a try so a corrupted index
        # error (some rows still have NULL first_name) doesn't kill
        # startup; the column can stay around harmlessly if drop fails.
        if _column_exists(conn, "users", "name"):
            try:
                conn.execute("ALTER TABLE users DROP COLUMN name")
                summary["name_column_dropped"] = True
            except sqlite3.OperationalError:
                # Index or trigger references it; leave the column in
                # place. Reads will continue to use first_name.
                pass

        _mark_migration(conn, "split_name_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


def migrate_group_members_v1() -> dict:
    """Backfill the group_members join table from users.research_group.

    Reason: membership became many-to-many (a user can belong to
    several labs). research_group stays as the user's *primary* group
    (single-valued attribution: X-Munin-Group, contributors.yaml);
    group_members is the source of truth for the full membership list.
    This one-shot copies every existing (research_group, user) pair into
    the join table. Gated by schema_migrations.name = 'group_members_v1'.
    """
    summary = {"already_run": False, "rows_backfilled": 0}
    conn = get_db()
    try:
        if _migration_applied(conn, "group_members_v1"):
            summary["already_run"] = True
            return summary
        rows = conn.execute(
            "SELECT id, research_group FROM users "
            "WHERE research_group IS NOT NULL AND research_group != ''"
        ).fetchall()
        now = datetime.now(timezone.utc).isoformat()
        for r in rows:
            conn.execute(
                "INSERT OR IGNORE INTO group_members (group_slug, user_id, added_at) "
                "VALUES (?, ?, ?)",
                (r["research_group"], r["id"], now),
            )
            summary["rows_backfilled"] += 1
        _mark_migration(conn, "group_members_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


def migrate_identity_email_v1() -> dict:
    """Give every user a frozen identity key: users.identity_email.

    Reason: every downstream service (chats, uploads, gateway keys and
    usage) stores user data under the X-Munin-Email header. That header
    used to carry whichever address the user typed at login, so signing
    in with an alias showed an empty account. It now carries
    identity_email instead: set once from the user's primary address and
    never changed, so neither logging in with an alias nor changing the
    primary address moves anyone's data. Adding the address that is
    another user's identity is refused (see _email_owner).

    This is the step before a numeric user id: identity_email maps one to
    one onto users.id. Gated by schema_migrations.name = 'identity_email_v1'.
    """
    summary = {"already_run": False, "rows_backfilled": 0}
    conn = get_db()
    try:
        if not _column_exists(conn, "users", "identity_email"):
            conn.execute("ALTER TABLE users ADD COLUMN identity_email TEXT")
        if _migration_applied(conn, "identity_email_v1"):
            summary["already_run"] = True
            conn.commit()
            return summary
        rows = conn.execute(
            "SELECT id FROM users WHERE identity_email IS NULL"
        ).fetchall()
        for r in rows:
            if _ensure_identity(conn, r["id"]):
                summary["rows_backfilled"] += 1
        # Profiles saved while signed in with an alias were keyed on the
        # alias. Move each onto the identity unless the identity already
        # has its own (which then wins).
        summary["profiles_moved"] = 0
        for table in ("user_profiles", "display_names"):
            alias_rows = conn.execute(
                f"""
                SELECT t.email AS alias, u.identity_email AS identity
                  FROM {table} t
                  JOIN user_emails ue ON ue.email = t.email
                  JOIN users u ON u.id = ue.user_id
                 WHERE u.identity_email IS NOT NULL AND t.email != u.identity_email
                """
            ).fetchall()
            for a in alias_rows:
                taken = conn.execute(
                    f"SELECT 1 FROM {table} WHERE email = ?", (a["identity"],)
                ).fetchone()
                if taken:
                    conn.execute(f"DELETE FROM {table} WHERE email = ?", (a["alias"],))
                else:
                    conn.execute(
                        f"UPDATE {table} SET email = ? WHERE email = ?",
                        (a["identity"], a["alias"]),
                    )
                    summary["profiles_moved"] += 1
        _mark_migration(conn, "identity_email_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


def user_key(user_id: int) -> str:
    """The key all of a user's data is stored under, in every service:
    "u" plus the users.id. Sent downstream as X-Munin-User. It never
    changes and never names an address, so addresses can be added, removed
    and handed to someone else without moving or exposing anyone's data."""
    return f"u{user_id}"


_USER_KEY_RE = re.compile(r"^u(\d+)$")


def migrate_user_key_v1() -> dict:
    """Move this service's own per-user rows (user_profiles, display_names)
    from address keys to user_key(), and drop the uniqueness guard on
    identity_email: once data is keyed by number, a removed address may go
    to another user. Other services' data moves with
    backend/scripts/maintenance/converge_emails.py (plan --to-user-key).
    Gated by schema_migrations.name = 'user_key_v1'."""
    summary = {"already_run": False, "profiles_moved": 0, "profiles_dropped": 0}
    conn = get_db()
    try:
        if _migration_applied(conn, "user_key_v1"):
            summary["already_run"] = True
            return summary
        conn.execute("DROP INDEX IF EXISTS idx_users_identity_email")
        # Every address a user has, plus the identity, maps to the user.
        rows = conn.execute(
            """
            SELECT ue.email AS addr, ue.user_id AS uid FROM user_emails ue
            UNION
            SELECT u.identity_email, u.id FROM users u WHERE u.identity_email IS NOT NULL
            """
        ).fetchall()
        for table in ("user_profiles", "display_names"):
            for r in rows:
                key = user_key(r["uid"])
                if not conn.execute(f"SELECT 1 FROM {table} WHERE email = ?", (r["addr"],)).fetchone():
                    continue
                if conn.execute(f"SELECT 1 FROM {table} WHERE email = ?", (key,)).fetchone():
                    conn.execute(f"DELETE FROM {table} WHERE email = ?", (r["addr"],))
                    summary["profiles_dropped"] += 1
                else:
                    conn.execute(f"UPDATE {table} SET email = ? WHERE email = ?", (key, r["addr"]))
                    summary["profiles_moved"] += 1
        _mark_migration(conn, "user_key_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


# Ids skipped once when an existing install first records deletions.
RETIRED_ID_GAP = 1000


def migrate_retired_user_ids_v1() -> dict:
    """Skip a block of ids once, on an install that already has users.

    Accounts deleted before retired_user_ids existed left no record, so the
    next ids may have belonged to one of them. Reserving a block above the
    highest id in use puts new accounts clear of all of those.
    Gated by schema_migrations.name = 'retired_user_ids_v1'."""
    summary = {"already_run": False, "reserved_up_to": None}
    conn = get_db()
    try:
        if _migration_applied(conn, "retired_user_ids_v1"):
            summary["already_run"] = True
            return summary
        top = conn.execute("SELECT MAX(id) AS n FROM users").fetchone()["n"]
        if top:
            summary["reserved_up_to"] = top + RETIRED_ID_GAP
            conn.execute(
                "INSERT OR IGNORE INTO retired_user_ids (id, retired_at) VALUES (?, ?)",
                (summary["reserved_up_to"], datetime.now(timezone.utc).isoformat()),
            )
        _mark_migration(conn, "retired_user_ids_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


# ── User lookup + mutation helpers ────────────────────────────────────────

def _ensure_identity(conn: sqlite3.Connection, user_id: int) -> str | None:
    """Return the user's identity_email, setting it from the primary (else
    alphabetically first) address when it is still empty."""
    row = conn.execute(
        "SELECT identity_email FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row:
        return None
    if row["identity_email"]:
        return row["identity_email"]
    em = conn.execute(
        "SELECT email FROM user_emails WHERE user_id = ? "
        "ORDER BY is_primary DESC, email ASC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not em:
        return None
    conn.execute(
        "UPDATE users SET identity_email = ? WHERE id = ? AND identity_email IS NULL",
        (em["email"], user_id),
    )
    return em["email"]


def _email_owner(conn: sqlite3.Connection, email: str) -> int | None:
    """The user an address belongs to as a sign-in address, or None."""
    row = conn.execute(
        "SELECT user_id FROM user_emails WHERE email = ?", (email.strip().lower(),)
    ).fetchone()
    return row["user_id"] if row else None


def lookup_user(email: str) -> dict | None:
    """Resolve a sign-in address, or a user key ("u12"), to its user.
    Returns None if not found."""
    email = email.strip().lower()
    conn = get_db()
    m = _USER_KEY_RE.match(email)
    user_id = int(m.group(1)) if m else _email_owner(conn, email)
    row = None
    if user_id is not None:
        row = conn.execute(
            "SELECT id, first_name, last_name, role, research_group, username "
            "FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        conn.close()
        return None
    identity = _ensure_identity(conn, row["id"])
    conn.commit()
    emails = [
        r["email"]
        for r in conn.execute(
            "SELECT email FROM user_emails WHERE user_id = ? ORDER BY is_primary DESC, email ASC",
            (row["id"],),
        ).fetchall()
    ]
    primary_row = conn.execute(
        "SELECT email FROM user_emails WHERE user_id = ? AND is_primary = 1",
        (row["id"],),
    ).fetchone()
    conn.close()
    return {
        "id": row["id"],
        "first_name": row["first_name"] or "",
        "last_name": row["last_name"] or "",
        "name": _compose_name(row["first_name"], row["last_name"]),
        "role": row["role"],
        "group": row["research_group"],
        "username": row["username"],
        "emails": emails,
        "primary_email": primary_row["email"] if primary_row else (emails[0] if emails else None),
        "identity_email": identity or email,
        "key": user_key(row["id"]),
    }


def user_groups(user_id: int) -> list[dict]:
    """Every group of a user, with the key that rights name."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT 'g' || i.id AS key, g.slug, g.display_name AS name FROM group_members m "
            "JOIN groups g ON g.slug = m.group_slug JOIN group_ids i ON i.slug = g.slug "
            "WHERE m.user_id = ? ORDER BY i.id", (user_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _compose_name(first: str | None, last: str | None) -> str:
    """Render a single display name from the first/last pair. Used in
    API response payloads so downstream services (retrieval's
    X-Munin-Name header, session greetings, the chat UI's left-rail
    user pill) keep working unchanged. Trims internal whitespace so a
    missing last_name doesn't render as "Bernd " with a trailing
    space."""
    f = (first or "").strip()
    l = (last or "").strip()
    if f and l:
        return f"{f} {l}"
    return f or l or ""


def _insert_user(conn: sqlite3.Connection, first_name: str,
                 last_name: str | None, role: str,
                 research_group: str | None = None,
                 username: str | None = None) -> int:
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        # The id is chosen inside the INSERT, so two at once cannot collide.
        "INSERT INTO users (id, first_name, last_name, role, research_group, "
        "username, created_at, updated_at) "
        "VALUES (1 + MAX(COALESCE((SELECT MAX(id) FROM users), 0), "
        "COALESCE((SELECT MAX(id) FROM retired_user_ids), 0)), "
        "?, ?, ?, ?, ?, ?, ?)",
        (first_name, last_name, role, research_group, username, now, now),
    )
    user_id = cur.lastrowid
    # The primary group is always also a membership; keep the join table
    # consistent so member counts and the Groups page see this user.
    if research_group:
        conn.execute(
            "INSERT OR IGNORE INTO group_members (group_slug, user_id, added_at) "
            "VALUES (?, ?, ?)",
            (research_group, user_id, now),
        )
    return user_id


def _attach_email(conn: sqlite3.Connection, user_id: int, email: str, is_primary: bool):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO user_emails (email, user_id, is_primary, added_at) VALUES (?, ?, ?, ?)",
        (email.strip().lower(), user_id, 1 if is_primary else 0, now),
    )
    if is_primary:
        _ensure_identity(conn, user_id)


def seed_users_from_whitelist() -> dict:
    """Additively import whitelist.csv rows whose email is absent from user_emails.

    Returns a small summary dict for logging. Never deletes; never modifies
    existing rows. Intended to run on startup and on SIGHUP.
    """
    if not WHITELIST_PATH.exists():
        return {"imported": 0, "skipped": 0, "missing_csv": True}

    imported = 0
    skipped = 0
    conn = get_db()
    try:
        with open(WHITELIST_PATH, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                email = (row.get("email") or "").strip().lower()
                if not email:
                    continue
                if _email_owner(conn, email) is not None:
                    skipped += 1
                    continue
                first = (row.get("first_name") or "").strip()
                last = (row.get("last_name") or "").strip() or None
                # Legacy single-`name` fallback in case the CSV
                # hasn't been migrated to the two-field shape yet.
                if not first:
                    legacy = (row.get("name") or "").strip()
                    if legacy:
                        first, _, rest = legacy.partition(" ")
                        last = rest.strip() or last
                if not first:
                    first = email
                role = (row.get("role") or "").strip() or "user"
                if role not in ("user", "group_leader", "admin"):
                    role = "user"
                user_id = _insert_user(
                    conn,
                    first_name=first,
                    last_name=last,
                    role=role,
                )
                _attach_email(conn, user_id, email, is_primary=True)
                imported += 1
        conn.commit()
    finally:
        conn.close()
    return {"imported": imported, "skipped": skipped, "missing_csv": False}


def count_users() -> int:
    conn = get_db()
    row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
    conn.close()
    return row["n"] if row else 0


def _upsert_group(conn: sqlite3.Connection, slug: str, display_name: str):
    now = datetime.now(timezone.utc).isoformat()
    existing = conn.execute(
        "SELECT slug FROM groups WHERE slug = ?", (slug,)
    ).fetchone()
    if existing:
        return
    conn.execute(
        "INSERT INTO groups (slug, display_name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (slug, display_name, now, now),
    )


def seed_contributors_from_yaml() -> dict:
    """One-shot import of contributors.yml into users + groups.

    Runs only once (gated by schema_migrations). For each YAML entry:
      - Ensure the research_group exists in `groups`.
      - For every email in the entry, look it up in user_emails.
        * If found, upgrade that user: role -> 'group_leader' (if
          currently 'user'), set research_group + username if unset.
          Attach any additional emails from the same entry to the
          same user.
        * If no email matches, create a new group_leader user.
      - Attribution metadata (research_group, username) is set only
        when currently empty, so admin edits made before this
        migration are never overwritten.
    """
    import yaml  # local import keeps cold-start cheap

    summary = {"created": 0, "promoted": 0, "groups": 0,
               "skipped_existing": 0, "missing_yaml": False, "already_run": False}

    conn = get_db()
    try:
        if _migration_applied(conn, "seed_contributors_v1"):
            summary["already_run"] = True
            return summary
        if not CONTRIBUTORS_PATH.exists():
            # Don't mark the migration applied — a later boot with the
            # YAML present should still be able to run the seed.
            summary["missing_yaml"] = True
            return summary

        try:
            with open(CONTRIBUTORS_PATH, encoding="utf-8") as f:
                doc = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError):
            summary["missing_yaml"] = True
            return summary

        for entry in doc.get("contributors", []) or []:
            emails: list[str] = []
            single = entry.get("email")
            if isinstance(single, str) and single.strip():
                emails.append(single.strip().lower())
            listed = entry.get("emails")
            if isinstance(listed, list):
                for a in listed:
                    if isinstance(a, str) and a.strip():
                        emails.append(a.strip().lower())
            if not emails:
                continue

            group_slug = (entry.get("research_group") or "").strip() or None
            group_display = (entry.get("research_group_display_name") or "").strip()
            username = (entry.get("username") or "").strip() or None
            display_name = (entry.get("display_name") or "").strip()

            if group_slug and group_display:
                pre = conn.execute(
                    "SELECT slug FROM groups WHERE slug = ?", (group_slug,)
                ).fetchone()
                _upsert_group(conn, group_slug, group_display)
                if not pre:
                    summary["groups"] += 1

            # Find an existing user via any of the entry's emails.
            existing_user_id: int | None = None
            for em in emails:
                owner = _email_owner(conn, em)
                if owner is not None:
                    existing_user_id = owner
                    break

            if existing_user_id is not None:
                # Promote + fill missing fields. Never overwrite existing
                # role-other-than-user or pre-set username/group.
                cur = conn.execute(
                    "SELECT role, research_group, username FROM users WHERE id = ?",
                    (existing_user_id,),
                ).fetchone()
                updates: list[tuple[str, object]] = []
                if cur["role"] == "user":
                    updates.append(("role", "group_leader"))
                if cur["research_group"] is None and group_slug:
                    updates.append(("research_group", group_slug))
                if cur["username"] is None and username:
                    updates.append(("username", username))
                if updates:
                    set_clause = ", ".join(f"{c} = ?" for c, _ in updates) + ", updated_at = ?"
                    params = [v for _, v in updates] + [
                        datetime.now(timezone.utc).isoformat(), existing_user_id,
                    ]
                    conn.execute(f"UPDATE users SET {set_clause} WHERE id = ?", params)
                    summary["promoted"] += 1
                else:
                    summary["skipped_existing"] += 1

                # Attach any of the entry's emails that aren't already on this user.
                for em in emails:
                    if _email_owner(conn, em) is None:
                        _attach_email(conn, existing_user_id, em, is_primary=False)
            else:
                # Brand new user from this YAML entry. The contributors
                # YAML carries a single `display_name`; we split on
                # whitespace to populate first/last, falling back to
                # the primary email when the display name is empty.
                raw_name = (display_name or emails[0]).strip()
                first, _, last = raw_name.partition(" ")
                new_id = _insert_user(
                    conn,
                    first_name=first.strip() or emails[0],
                    last_name=last.strip() or None,
                    role="group_leader",
                    research_group=group_slug,
                    username=username,
                )
                _attach_email(conn, new_id, emails[0], is_primary=True)
                for em in emails[1:]:
                    _attach_email(conn, new_id, em, is_primary=False)
                summary["created"] += 1

        _mark_migration(conn, "seed_contributors_v1")
        conn.commit()
    finally:
        conn.close()
    return summary


def emit_contributors_yaml() -> str:
    """Regenerate cluster-compatible contributors.yml from the DB.

    Emits one entry per user that has a research_group set and is
    eligible to contribute (role in group_leader / admin). Users
    with one email use the `email:` form; users with multiple emails
    use the `emails:` form (preserving the original schema).
    """
    conn = get_db()
    rows = conn.execute(
        """
        SELECT u.id, u.first_name, u.last_name, u.username,
               u.research_group AS slug, g.display_name AS group_display
          FROM users u
          JOIN groups g ON g.slug = u.research_group
         WHERE u.role IN ('group_leader', 'admin')
           AND u.research_group IS NOT NULL
         ORDER BY g.display_name, LOWER(u.last_name), LOWER(u.first_name)
        """
    ).fetchall()

    lines: list[str] = []
    lines.append("# Auto-generated by munin-auth /admin/contributors.yaml.")
    lines.append("# DO NOT edit by hand: the auth DB is the source of truth and")
    lines.append("# the cluster overwrites this file on the next sync.")
    lines.append(f"# Generated at {datetime.now(timezone.utc).isoformat()}")
    lines.append("")
    lines.append("contributors:")

    if not rows:
        lines.append("  []")
        conn.close()
        return "\n".join(lines) + "\n"

    for row in rows:
        emails = [
            r["email"]
            for r in conn.execute(
                "SELECT email FROM user_emails WHERE user_id = ? "
                "ORDER BY is_primary DESC, email ASC",
                (row["id"],),
            ).fetchall()
        ]
        if not emails:
            continue
        if len(emails) == 1:
            lines.append(f"  - email: {emails[0]}")
        else:
            lines.append("  - emails:")
            for em in emails:
                lines.append(f"      - {em}")
        if row["username"]:
            lines.append(f"    username: {row['username']}")
        lines.append(
            f"    display_name: {_yaml_str(_compose_name(row['first_name'], row['last_name']))}"
        )
        lines.append(f"    research_group: {row['slug']}")
        lines.append(f"    research_group_display_name: {_yaml_str(row['group_display'])}")
    conn.close()
    return "\n".join(lines) + "\n"


def _yaml_str(s: str) -> str:
    """Minimal YAML scalar quoting: quote if it contains a colon or starts with
    a character that would otherwise be parsed as something special."""
    if not s:
        return '""'
    if any(ch in s for ch in (":", "#", "{", "}", "[", "]", "&", "*", "!", "|", ">", "'", '"', "%", "@", "`")):
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def _header_safe(value: str) -> str:
    """Strip non-ASCII so a value can ride in a forward-auth header.

    Starlette encodes response headers as latin-1, so a name outside that
    range ("Lukasz" with a slashed L, any CJK name) raises inside the
    Response constructor and 500s /auth/check, which fails forward-auth
    and locks the user out of every protected route. Latin-1-representable
    accents survived this far but then died one hop later, where httpx
    encodes request headers as ASCII (see gateway header_safe()). Strip to
    the intersection here so neither boundary can fire. Of a name in Greek or
    Chinese only the spaces are left, and a value that is blank or ends in one
    is refused as well.

    Display fidelity is unaffected: the UI reads names from /auth/me and
    /api/profile as JSON, which is UTF-8 and carries the real spelling.
    """
    return value.encode("ascii", "ignore").decode("ascii").strip()


def get_display_name(email: str) -> str | None:
    conn = get_db()
    row = conn.execute("SELECT name FROM display_names WHERE email = ?", (email,)).fetchone()
    conn.close()
    return row["name"] if row else None


def set_display_name(email: str, name: str):
    conn = get_db()
    conn.execute(
        "INSERT INTO display_names (email, name) VALUES (?, ?) ON CONFLICT(email) DO UPDATE SET name = ?",
        (email, name, name),
    )
    conn.commit()
    conn.close()


def get_user_profile(email: str) -> dict | None:
    conn = get_db()
    row = conn.execute("SELECT full_name, nickname, avatar FROM user_profiles WHERE email = ?", (email,)).fetchone()
    conn.close()
    if not row:
        return None
    return {"full_name": row["full_name"], "nickname": row["nickname"], "avatar": row["avatar"]}


def set_user_profile(email: str, full_name: str | None, nickname: str | None, avatar: str | None):
    conn = get_db()
    existing = conn.execute("SELECT email FROM user_profiles WHERE email = ?", (email,)).fetchone()
    if existing:
        updates = []
        params = []
        if full_name is not None:
            updates.append("full_name = ?")
            params.append(full_name)
        if nickname is not None:
            updates.append("nickname = ?")
            params.append(nickname)
        if avatar is not None:
            updates.append("avatar = ?")
            params.append(avatar)
        if updates:
            params.append(email)
            conn.execute(f"UPDATE user_profiles SET {', '.join(updates)} WHERE email = ?", params)
    else:
        conn.execute(
            "INSERT INTO user_profiles (email, full_name, nickname, avatar) VALUES (?, ?, ?, ?)",
            (email, full_name, nickname, avatar),
        )
    conn.commit()
    conn.close()


# ── Blocked accounts ─────────────────────────────────────────────────────────

BLOCKED_MESSAGE = "Your access has been blocked by an admin."


def _is_blocked(conn: sqlite3.Connection, key: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM user_blocks WHERE user_key = ?", (key,)).fetchone() is not None


def is_blocked(key: str) -> bool:
    conn = get_db()
    try:
        return _is_blocked(conn, key)
    finally:
        conn.close()


def set_blocked(key: str, blocked: bool) -> int:
    """Store or clear a block and return how many sessions it ended. A block
    ends the sessions of every address of the account in the same transaction.
    A key without an account is stored too: the gateway repeats until its list
    and this one agree."""
    conn = get_db()
    ended = 0
    try:
        if blocked:
            conn.execute("INSERT OR IGNORE INTO user_blocks (user_key, blocked_at) VALUES (?, ?)",
                         (key, datetime.now(timezone.utc).isoformat()))
            # 'u' || user_id is user_key() in SQL.
            mine = "email IN (SELECT email FROM user_emails WHERE 'u' || user_id = ?)"
            conn.execute("INSERT OR IGNORE INTO blocked_sessions (token, user_key) "
                         f"SELECT token, ? FROM sessions WHERE {mine} AND expires_at > ?",
                         (key, key, datetime.now(timezone.utc).isoformat()))
            ended = conn.execute(f"DELETE FROM sessions WHERE {mine}", (key,)).rowcount
        else:
            conn.execute("DELETE FROM blocked_sessions WHERE user_key = ?", (key,))
            conn.execute("DELETE FROM user_blocks WHERE user_key = ?", (key,))
        conn.commit()
    finally:
        conn.close()
    return ended


def ended_by_block(signed_token: str) -> bool:
    """Whether this was a valid session until its account was blocked, and the
    account still is."""
    try:
        token = signer.unsign(signed_token, max_age=SESSION_MAX_AGE).decode()
    except BadSignature:
        return False
    conn = get_db()
    try:
        row = conn.execute("SELECT user_key FROM blocked_sessions WHERE token = ?", (token,)).fetchone()
        return row is not None and _is_blocked(conn, row["user_key"])
    finally:
        conn.close()


def create_session(email: str, name: str) -> str | None:
    """Create a new session and return the signed token, or None if the
    address belongs to a blocked account."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=SESSION_MAX_AGE)
    conn = get_db()
    try:
        # Take the write lock before the check, so a block cannot fall between
        # the check and the insert.
        conn.execute("BEGIN IMMEDIATE")
        owner = _email_owner(conn, email)
        if owner is not None and _is_blocked(conn, user_key(owner)):
            return None
        conn.execute(
            "INSERT INTO sessions (token, email, name, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (token, email, name, now.isoformat(), expires.isoformat()),
        )
        conn.commit()
    finally:
        conn.close()
    return signer.sign(token).decode()


def validate_session(signed_token: str) -> dict | None:
    """Validate a signed session token. Returns {user, email, login_email, name} or None."""
    try:
        token = signer.unsign(signed_token, max_age=SESSION_MAX_AGE).decode()
    except BadSignature:
        return None

    conn = get_db()
    row = conn.execute("SELECT email, name, expires_at FROM sessions WHERE token = ?", (token,)).fetchone()
    conn.close()

    if not row:
        return None

    expires = datetime.fromisoformat(row["expires_at"])
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires:
        return None

    # `user` is the account's key (user_key), the same whichever address
    # the user signed in with; everything stored per user keys on it.
    # `email` is the primary address, for display and mail. `login_email`
    # is the address typed at login. A session whose account is gone is
    # no session, and neither is one whose account is blocked.
    user = lookup_user(row["email"])
    if not user or is_blocked(user["key"]):
        return None
    return {"user": user["key"], "email": user["primary_email"] or row["email"],
            "login_email": row["email"], "name": row["name"]}


def delete_session(signed_token: str):
    """Delete a session from the database."""
    try:
        token = signer.unsign(signed_token, max_age=SESSION_MAX_AGE).decode()
    except BadSignature:
        return
    conn = get_db()
    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
    conn.execute("DELETE FROM blocked_sessions WHERE token = ?", (token,))
    conn.commit()
    conn.close()


# ── Rate Limiting ────────────────────────────────────────────────────────────

def check_rate(store: dict[str, list[float]], key: str, limit: int, window: int = 900) -> bool:
    """Return True if under the rate limit."""
    now = time.time()
    timestamps = store.get(key, [])
    timestamps = [t for t in timestamps if now - t < window]
    store[key] = timestamps
    return len(timestamps) < limit


def record_rate(store: dict[str, list[float]], key: str):
    store.setdefault(key, []).append(time.time())


# ── OTP ──────────────────────────────────────────────────────────────────────

# A re-request reuses a code with at least this many seconds left, so it does
# not kill the code in a mail still on its way.
OTP_REUSE_MIN_REMAINING = 120
# Lets a code keep saying its full lifetime in the seconds after it is issued.
OTP_MINUTES_LEFT_SLACK = 15
VERIFY_ATTEMPT_LIMIT = 5
# How long the verify page can still ask how a login mail went.
SEND_STATUS_TTL = 900
LOCKOUT_MESSAGE = "Too many failed attempts. Please wait 15 minutes, then request a new code."


def generate_otp(email: str) -> str:
    """Return the email's live 6-digit OTP, or generate and store a new one.

    Reuse keeps the expiry and the attempt count, so re-requesting never buys
    more time or more guesses."""
    entry = otp_store.get(email)
    if entry and entry["expires"] - time.time() >= OTP_REUSE_MIN_REMAINING:
        return entry["code"]
    code = f"{secrets.randbelow(1000000):06d}"
    otp_store[email] = {
        "code": code,
        "expires": time.time() + OTP_EXPIRY,
        "attempts": 0,
        "sends": 0,
    }
    return code


def otp_minutes_left(email: str) -> int:
    """Whole minutes the email's code has left, rounded down so a reused code
    is not promised time it does not have. The full lifetime if there is none."""
    entry = otp_store.get(email)
    if not entry:
        return OTP_EXPIRY // 60
    return max(1, int(entry["expires"] - time.time() + OTP_MINUTES_LEFT_SLACK) // 60)


def verify_attempts_left(email: str, window: int = 900) -> int:
    """How many failures rate_verify still allows. Unlike check_rate, this
    creates no entry, so viewing GET /verify leaves the store alone."""
    now = time.time()
    used = sum(1 for t in rate_verify.get(email, []) if now - t < window)
    return max(0, VERIFY_ATTEMPT_LIMIT - used)


def verify_otp(email: str, code: str) -> tuple[bool, str]:
    """Verify an OTP. Returns (success, error_message)."""
    entry = otp_store.get(email)
    if not entry:
        return False, "No code found. Please request a new one."
    if time.time() > entry["expires"]:
        del otp_store[email]
        return False, "Code expired. Please request a new one."
    if entry["code"] != code.strip():
        entry["attempts"] += 1
        if entry["attempts"] >= VERIFY_ATTEMPT_LIMIT:
            del otp_store[email]
            return False, LOCKOUT_MESSAGE
        # The caller records this failure after we return, hence the - 1.
        left = verify_attempts_left(email) - 1
        return False, f"Invalid code. {left} attempt{'' if left == 1 else 's'} left."
    del otp_store[email]
    return True, ""


# ── Email ────────────────────────────────────────────────────────────────────

def _ascii_domain(domain: str) -> str:
    """The domain as a Message-ID can carry it, or localhost if it has no such form."""
    try:
        return domain.encode("idna").decode("ascii") or "localhost"
    except UnicodeError:
        return "localhost"


# What each kind of code mail says. "alias" confirms an address a signed-in
# user is adding; its code is stored under a separate key (alias_otp_key) so
# it can never complete a login, and a login code can never confirm an alias.
OTP_MAIL_TEXT = {
    "login": {
        "title": f"Your {PRODUCT.name} login code",
        "subject": f"{PRODUCT.name} login code: {{code}}",
        "intro": "Your login code is:",
        "instruction": f"Enter this code on the {PRODUCT.name} sign-in page you just opened.",
        "plain": f"Your {PRODUCT.name} login code is: {{code}}",
    },
    "alias": {
        "title": f"Confirm your email address for {PRODUCT.name}",
        "subject": f"{PRODUCT.name}: confirm this email address: {{code}}",
        "intro": f"To add this address to your {PRODUCT.name} account, enter this code:",
        "instruction": f"Enter it in {PRODUCT.name} under Settings, Email addresses. It does not sign you in.",
        "plain": f"To add this address to your {PRODUCT.name} account, enter this code: {{code}}",
    },
}


def build_otp_message(email: str, code: str, name: str, purpose: str = "login",
                      otp_key: str | None = None) -> MIMEMultipart:
    """Build a code email: a plain-text part and the HTML template."""
    text = OTP_MAIL_TEXT[purpose]
    expiry_minutes = otp_minutes_left(otp_key or email)
    tmpl = templates.get_template("email_otp.html")
    html_body = tmpl.render(code=code, name=name, expiry_minutes=expiry_minutes,
                            title=text["title"], intro=text["intro"],
                            instruction=text["instruction"])

    plain_body = (
        f"Hi {name},\n\n"
        f"{text['plain'].format(code=code)}\n\n"
        f"{text['instruction']}\n"
        f"It expires in {expiry_minutes} minutes.\n\n"
        "If you didn't request this code, you can safely ignore this email.\n"
    )
    if SUPPORT_EMAIL:
        plain_body += f"Need help? Write to {SUPPORT_EMAIL}.\n"

    msg = MIMEMultipart("alternative")
    _address(msg, email, text["subject"].format(code=code))
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    return msg


def _address(msg, to: str, subject: str):
    sender_domain = parseaddr(SMTP_SENDER)[1].rpartition("@")[2]
    msg["From"] = SMTP_SENDER
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(usegmt=True)
    msg["Message-ID"] = make_msgid(domain=_ascii_domain(sender_domain))


async def _smtp_send(msg, what: str):
    """Send one mail, retrying transient SMTP failures. Production logs showed
    1 slow connect timeout in about 32 attempts; without a retry that user
    sees "Failed to send email" after waiting out SMTP_TIMEOUT."""
    to = msg["To"]
    started = time.monotonic()
    last_exc: Exception | None = None
    for attempt in range(1, SMTP_MAX_ATTEMPTS + 1):
        try:
            await aiosmtplib.send(
                msg,
                hostname=SMTP_HOST,
                port=SMTP_PORT,
                username=SMTP_USERNAME,
                password=SMTP_PASSWORD,
                start_tls=True,
                timeout=SMTP_TIMEOUT,
            )
            log.info("%s email to %s sent in %.1fs on attempt %d/%d",
                     what, to, time.monotonic() - started, attempt, SMTP_MAX_ATTEMPTS)
            return
        except (aiosmtplib.SMTPException, OSError, asyncio.TimeoutError) as e:
            last_exc = e
            log.warning("%s email to %s failed (attempt %d/%d): %s: %s",
                        what, to, attempt, SMTP_MAX_ATTEMPTS, type(e).__name__, e)
            if attempt < SMTP_MAX_ATTEMPTS:
                await asyncio.sleep(SMTP_RETRY_BASE_DELAY * attempt)
    assert last_exc is not None
    raise last_exc


async def send_otp_email(email: str, code: str, name: str, purpose: str = "login",
                         otp_key: str | None = None):
    """Send a code via SMTP, or log it when AUTH_DEV_ECHO_OTP is set.

    The dev branch returns BEFORE any SMTP work, so a host with no mail relay
    (and no credentials configured) can still complete a login.
    """
    if DEV_ECHO_OTP:
        log.warning(
            "AUTH_DEV_ECHO_OTP is on: %s code for %s is %s "
            "(not emailed; unset AUTH_DEV_ECHO_OTP for real delivery)",
            purpose, email, code)
        return
    await _smtp_send(build_otp_message(email, code, name, purpose, otp_key), "OTP")


async def send_alias_added_notice(primary: str, name: str, added: str):
    """Tell the primary address that another address can now sign in to the
    account, so a session someone else took over cannot add theirs quietly.
    Best effort: a failure is logged, the address stays added."""
    body = (
        f"Hi {name},\n\n"
        f"The address {added} was added to your {PRODUCT.name} account and can now be "
        "used to sign in.\n\n"
        "If this was you, there is nothing to do. If it was not, remove it in "
        f"{PRODUCT.name} under Settings, Email addresses"
        + (f", and write to {SUPPORT_EMAIL}." if SUPPORT_EMAIL else ".")
        + "\n"
    )
    if DEV_ECHO_OTP:
        log.warning("AUTH_DEV_ECHO_OTP is on: alias notice to %s not emailed", primary)
        return
    msg = MIMEText(body, "plain")
    _address(msg, primary, f"{PRODUCT.name}: an email address was added to your account")
    try:
        await _smtp_send(msg, "Alias notice")
    except Exception as e:  # noqa: BLE001
        log.error("Alias notice to %s failed: %s: %s", primary, type(e).__name__, e)


def start_send_status() -> str:
    """Record a login mail as on its way and return its id. The id is what lets
    the page ask about this one mail: GET /verify needs no login, so a status
    looked up by email would tell anyone that a sign-in is in progress."""
    now = time.time()
    for send_id in [k for k, v in send_status.items() if now - v["created"] > SEND_STATUS_TTL]:
        del send_status[send_id]
    send_id = secrets.token_urlsafe(16)
    send_status[send_id] = {"state": "sending", "created": now}
    return send_id


def read_send_state(send_id: str) -> str:
    """sending, sent or failed. Unknown once the entry has aged out or the
    service restarted, in which case the mail may never have gone out."""
    entry = send_status.get(send_id)
    return entry["state"] if entry else "unknown"


async def deliver_otp(send_id: str, email: str, code: str, name: str,
                      purpose: str = "login", otp_key: str | None = None):
    """Send the login mail after the response has gone out, and record how it
    went for the verify page. The relay takes seconds to accept a mail, and on a
    stalled connection much longer, which used to hold the login page."""
    try:
        await send_otp_email(email, code, name, purpose, otp_key)
    except Exception as e:
        log.error("OTP send ultimately failed for %s after %d attempts: %s: %s",
                  email, SMTP_MAX_ATTEMPTS, type(e).__name__, e)
        send_status[send_id]["state"] = "failed"
        return
    send_status[send_id]["state"] = "sent"
    # The entry can be gone if the code was used while this mail was on its way.
    entry = otp_store.get(otp_key or email)
    if entry and entry["code"] == code:
        entry["sends"] += 1


# ── Startup ──────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    if DEV_ECHO_OTP:
        # Loud on every boot, on purpose. This is the difference between a
        # demo instance and one where reading the logs is enough to sign in
        # as any whitelisted user.
        log.warning("=" * 72)
        log.warning("AUTH_DEV_ECHO_OTP IS ENABLED - login codes are written to")
        log.warning("this log instead of being emailed. Development and demo")
        log.warning("use only. Do NOT run a real deployment like this.")
        log.warning("=" * 72)
    init_db()
    migrate_split_name_v1()
    migrate_group_members_v1()
    migrate_identity_email_v1()
    migrate_user_key_v1()
    migrate_retired_user_ids_v1()
    seed_users_from_whitelist()
    seed_contributors_from_yaml()


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, redirect: str = ""):
    tmpl = templates.get_template("login.html")
    return tmpl.render(error="", redirect=redirect, email="")


@app.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    background_tasks: BackgroundTasks,
    email: str = Form(...),
    redirect: str = Form(""),
):
    typed_email = email.strip()
    email = typed_email.lower()
    tmpl = templates.get_template("login.html")

    user = lookup_user(email)
    if not user:
        # The template words this one, because it carries a mailto link.
        return tmpl.render(error="", unknown_account=True, redirect=redirect, email=typed_email)

    if not check_rate(rate_send, email, limit=3):
        return tmpl.render(error="Too many code requests. Please wait 15 minutes.",
                           redirect=redirect, email=typed_email)

    code = generate_otp(email)
    record_rate(rate_send, email)

    send_id = start_send_status()
    background_tasks.add_task(deliver_otp, send_id, email, code, user["name"])

    query = {"email": email, "send": send_id}
    # GET /verify needs no login, so these travel from here: it must not read
    # per-account state out of otp_store for whoever opens the URL.
    minutes = otp_minutes_left(email)
    if minutes < OTP_EXPIRY // 60:
        query["minutes"] = minutes
    if otp_store[email]["sends"] > 0:
        query["resent"] = "1"
    if redirect:
        query["redirect"] = redirect
    return RedirectResponse(url=f"/verify?{urlencode(query)}", status_code=303)


def _render_verify(
    email: str,
    redirect: str,
    error: str = "",
    expiry_minutes: int = 0,
    same_code_resent: bool = False,
    send_id: str = "",
    blocked: bool = False,
) -> str:
    """Render the verify page, disabled with the lockout message at the limit.
    With no expiry_minutes, the page does not state an expiry. With a send_id,
    it follows that mail; without one, it reads as if the code has gone out."""
    locked = verify_attempts_left(email) == 0
    return templates.get_template("verify.html").render(
        email=email,
        error=LOCKOUT_MESSAGE if locked else error,
        redirect=redirect,
        locked=locked,
        blocked=blocked,
        expiry_minutes=expiry_minutes,
        same_code_resent=same_code_resent,
        send_id=send_id,
        send_state=read_send_state(send_id) if send_id else "sent",
    )


@app.get("/verify", response_class=HTMLResponse)
async def verify_page(
    email: str = "",
    redirect: str = "",
    minutes: int = 0,
    resent: bool = False,
    send: str = "",
):
    email = email.strip().lower()
    if not email:
        query = urlencode({"redirect": redirect}) if redirect else ""
        return RedirectResponse(url=f"/login?{query}" if query else "/login", status_code=303)
    full = OTP_EXPIRY // 60
    return _render_verify(
        email,
        redirect,
        expiry_minutes=minutes if 0 < minutes <= full else full,
        same_code_resent=resent,
        send_id=send,
    )


@app.get("/verify/status")
async def verify_status(send: str = ""):
    return JSONResponse({"state": read_send_state(send)},
                        headers={"Cache-Control": "no-store"})


@app.post("/verify")
async def verify_submit(
    email: str = Form(...),
    code: str = Form(...),
    redirect: str = Form(""),
):
    email = email.strip().lower()
    code = re.sub(r"[^0-9]", "", code)

    if not check_rate(rate_verify, email, limit=VERIFY_ATTEMPT_LIMIT):
        return HTMLResponse(_render_verify(email, redirect))

    success, error_msg = verify_otp(email, code)

    if not success:
        record_rate(rate_verify, email)
        return HTMLResponse(_render_verify(email, redirect, error_msg))

    rate_verify.pop(email, None)
    user = lookup_user(email)
    name = user["name"] if user else email
    signed_token = create_session(email, name)
    if signed_token is None:
        # Said only now: whoever has not proven the address must not learn
        # that its account is blocked.
        return HTMLResponse(_render_verify(email, redirect, BLOCKED_MESSAGE, blocked=True),
                            status_code=403)

    dest = redirect if is_own_url(redirect) else (SITE_URL or "/")
    response = RedirectResponse(url=dest, status_code=303)
    response.set_cookie(
        key="munin_session",
        value=signed_token,
        domain=COOKIE_DOMAIN,
        max_age=SESSION_MAX_AGE,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@app.get("/auth/check")
async def auth_check(request: Request):
    cookie = request.cookies.get("munin_session")
    if not cookie:
        return Response(status_code=401)

    session = validate_session(cookie)
    if not session:
        return Response(status_code=401)

    profile = get_user_profile(session["user"]) or {}
    name = (
        profile.get("nickname")
        or profile.get("full_name")
        or get_display_name(session["user"])
        or session["name"]
    )
    user = lookup_user(session["email"])
    role = user["role"] if user else "user"
    headers = {
        "X-Munin-User": session["user"],
        "X-Munin-Email": _header_safe(session["email"]),
        "X-Munin-Name": _header_safe(name),
        "X-Munin-Role": _header_safe(role),
    }
    if user and user["group"]:
        headers["X-Munin-Group"] = _header_safe(user["group"])
    return Response(status_code=200, headers=headers)


@app.get("/auth/me")
async def auth_me(request: Request):
    cookie = request.cookies.get("munin_session")
    if not cookie:
        return JSONResponse({"error": "not authenticated"}, status_code=401)

    session = validate_session(cookie)
    if not session:
        if ended_by_block(cookie):
            # The form every part of Munin answers with, for the open chat page.
            return JSONResponse({"error": {"code": "user_blocked", "message": BLOCKED_MESSAGE}},
                                status_code=403)
        return JSONResponse({"error": "invalid session"}, status_code=401)

    profile = get_user_profile(session["user"]) or {}
    # Greeting name priority: nickname > full_name > display_name (legacy) > whitelist name
    greeting_name = (
        profile.get("nickname")
        or profile.get("full_name")
        or get_display_name(session["user"])
        or session["name"]
    )
    return JSONResponse({
        "email": session["email"],
        "login_email": session["login_email"],
        "user": session["user"],
        "name": greeting_name,
        "full_name": profile.get("full_name") or session["name"],
        "nickname": profile.get("nickname") or "",
        "avatar": profile.get("avatar") or "",
    })


@app.patch("/auth/me")
async def auth_me_update(request: Request):
    cookie = request.cookies.get("munin_session")
    if not cookie:
        return JSONResponse({"error": "not authenticated"}, status_code=401)

    session = validate_session(cookie)
    if not session:
        return JSONResponse({"error": "invalid session"}, status_code=401)

    body = await request.json()
    full_name = body.get("full_name")
    nickname = body.get("nickname")
    avatar = body.get("avatar")

    # Validate lengths
    if full_name is not None:
        full_name = full_name.strip()
        if len(full_name) > 100:
            return JSONResponse({"error": "full_name must be under 100 characters"}, status_code=400)
    if nickname is not None:
        nickname = nickname.strip()
        if len(nickname) > 50:
            return JSONResponse({"error": "nickname must be under 50 characters"}, status_code=400)
    if avatar is not None and len(avatar) > 200_000:
        return JSONResponse({"error": "avatar too large"}, status_code=400)

    set_user_profile(session["user"], full_name, nickname, avatar)

    # Return updated profile
    profile = get_user_profile(session["user"]) or {}
    greeting_name = (
        profile.get("nickname")
        or profile.get("full_name")
        or get_display_name(session["user"])
        or session["name"]
    )
    return JSONResponse({
        "email": session["email"],
        "login_email": session["login_email"],
        "user": session["user"],
        "name": greeting_name,
        "full_name": profile.get("full_name") or session["name"],
        "nickname": profile.get("nickname") or "",
        "avatar": profile.get("avatar") or "",
    })


@app.post("/logout")
async def logout(request: Request):
    cookie = request.cookies.get("munin_session")
    if cookie:
        delete_session(cookie)

    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(key="munin_session", domain=COOKIE_DOMAIN)
    return response


# ── Support Contact ──────────────────────────────────────────────────────

# ── Self-service email addresses ────────────────────────────────────────────
#
# A signed-in user can add addresses to sign in with. The new address must
# prove itself with a code mailed to it. That code lives under
# alias_otp_key(), never under the bare address a login code uses, so it
# cannot complete a login, and a login code cannot confirm an address. The
# key also carries the user id, so a code only ever attaches the address to
# the account that asked for it. The primary address is told once one is
# added.

ALIAS_REQUEST_LIMIT = 3  # code requests per user per 15 minutes


def alias_otp_key(user_id: int, email: str) -> str:
    return f"alias:{user_id}:{email}"


def _session_account(request: Request):
    """(session, user) for the cookie, or (None, error response)."""
    cookie = request.cookies.get("munin_session")
    session = validate_session(cookie) if cookie else None
    if not session:
        return None, JSONResponse({"error": "not authenticated"}, status_code=401)
    user = lookup_user(session["email"])
    if not user:
        return None, JSONResponse({"error": "account not found"}, status_code=401)
    return (session, user), None


def _my_emails(user_id: int, login_email: str) -> dict:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT email, is_primary FROM user_emails WHERE user_id = ? "
            "ORDER BY is_primary DESC, email ASC",
            (user_id,),
        ).fetchall()
    finally:
        conn.close()
    return {
        "emails": [
            {"email": r["email"], "primary": bool(r["is_primary"]),
             "current": r["email"] == login_email}
            for r in rows
        ],
        "max": MAX_EMAILS_PER_USER,
    }


def _clean_new_address(raw) -> str | None:
    email = (raw or "").strip().lower()
    local, _, domain = email.partition("@")
    if not local or "." not in domain or len(email) > 254 or any(c.isspace() for c in email):
        return None
    return email


def _alias_refusal(conn: sqlite3.Connection, user_id: int, email: str) -> tuple[int, str] | None:
    owner = _email_owner(conn, email)
    if owner == user_id:
        return 409, "This address is already on your account."
    if owner is not None:
        return 409, "This address cannot be added. If it is yours, contact support."
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM user_emails WHERE user_id = ?", (user_id,)
    ).fetchone()["n"]
    if n >= MAX_EMAILS_PER_USER:
        return 409, f"An account can have at most {MAX_EMAILS_PER_USER} addresses."
    return None


@app.get("/auth/me/emails")
async def my_emails(request: Request):
    acct, err = _session_account(request)
    if err:
        return err
    session, user = acct
    return JSONResponse(_my_emails(user["id"], session["login_email"]))


@app.post("/auth/me/emails")
async def my_emails_request(request: Request, background_tasks: BackgroundTasks):
    """Mail a confirmation code to an address the user wants to add."""
    acct, err = _session_account(request)
    if err:
        return err
    _, user = acct
    body = await request.json()
    email = _clean_new_address(body.get("email"))
    if not email:
        return JSONResponse({"error": "Enter a valid email address."}, status_code=400)
    conn = get_db()
    try:
        refused = _alias_refusal(conn, user["id"], email)
    finally:
        conn.close()
    if refused:
        return JSONResponse({"error": refused[1]}, status_code=refused[0])

    per_user = f"alias-request:{user['id']}"
    if not check_rate(rate_send, per_user, limit=ALIAS_REQUEST_LIMIT):
        return JSONResponse({"error": "Too many code requests. Please wait 15 minutes."},
                            status_code=429)
    key = alias_otp_key(user["id"], email)
    code = generate_otp(key)
    record_rate(rate_send, per_user)
    send_id = start_send_status()
    background_tasks.add_task(deliver_otp, send_id, email, code, user["name"],
                              "alias", key)
    return JSONResponse({"email": email, "send": send_id,
                         "expiry_minutes": otp_minutes_left(key)}, status_code=202)


@app.post("/auth/me/emails/verify")
async def my_emails_verify(request: Request, background_tasks: BackgroundTasks):
    """Attach the address once its code checks out."""
    acct, err = _session_account(request)
    if err:
        return err
    session, user = acct
    body = await request.json()
    email = _clean_new_address(body.get("email"))
    code = re.sub(r"[^0-9]", "", str(body.get("code") or ""))
    if not email or not code:
        return JSONResponse({"error": "Enter the code from the email."}, status_code=400)

    key = alias_otp_key(user["id"], email)
    if not check_rate(rate_verify, key, limit=VERIFY_ATTEMPT_LIMIT):
        return JSONResponse({"error": LOCKOUT_MESSAGE}, status_code=429)
    ok, msg = verify_otp(key, code)
    if not ok:
        record_rate(rate_verify, key)
        return JSONResponse({"error": msg}, status_code=400)
    rate_verify.pop(key, None)

    conn = get_db()
    try:
        # Checked again: the address may have been taken, or the cap
        # reached, while the code was in the mail.
        refused = _alias_refusal(conn, user["id"], email)
        if refused:
            return JSONResponse({"error": refused[1]}, status_code=refused[0])
        _attach_email(conn, user["id"], email, is_primary=False)
        _touch_user(conn, user["id"])
        conn.commit()
    finally:
        conn.close()
    log.info("user %s added a sign-in address", user["id"])
    background_tasks.add_task(send_alias_added_notice, user["primary_email"],
                              user["name"], email)
    return JSONResponse(_my_emails(user["id"], session["login_email"]))


@app.delete("/auth/me/emails/{email}")
async def my_emails_remove(email: str, request: Request):
    acct, err = _session_account(request)
    if err:
        return err
    session, user = acct
    email = email.strip().lower()
    if email == session["login_email"]:
        return JSONResponse(
            {"error": "You are signed in with this address. Sign in with another one to remove it."},
            status_code=409)
    conn = get_db()
    try:
        failed = _remove_email(conn, user["id"], email)
        if failed:
            return JSONResponse({"error": failed[1]}, status_code=failed[0])
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(_my_emails(user["id"], session["login_email"]))


@app.put("/auth/me/emails/{email}/primary")
async def my_emails_primary(email: str, request: Request):
    acct, err = _session_account(request)
    if err:
        return err
    session, user = acct
    conn = get_db()
    try:
        failed = _make_primary(conn, user["id"], email.strip().lower())
        if failed:
            return JSONResponse({"error": failed[1]}, status_code=failed[0])
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(_my_emails(user["id"], session["login_email"]))


SUPPORT_RATE_LIMIT = 3  # max 3 support messages per hour

@app.post("/support/contact")
async def support_contact(request: Request):
    cookie = request.cookies.get("munin_session")
    if not cookie:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    session = validate_session(cookie)
    if not session:
        return JSONResponse({"error": "Invalid session"}, status_code=401)

    # Replies go to the address the user signed in with.
    sender_email = session["login_email"]
    sender_name = session["name"]

    # Rate limit: 3 per hour
    now = time.time()
    timestamps = rate_support.get(sender_email, [])
    timestamps = [t for t in timestamps if now - t < 3600]
    rate_support[sender_email] = timestamps
    if len(timestamps) >= SUPPORT_RATE_LIMIT:
        return JSONResponse({"error": "Too many support requests. Please try again later."}, status_code=429)

    body = await request.json()
    subject = (body.get("subject") or "").strip()[:200]
    message = (body.get("message") or "").strip()[:5000]

    if not message:
        return JSONResponse({"error": "Message is required."}, status_code=400)

    email_subject = f"[{PRODUCT.name} Support] {subject}" if subject else f"[{PRODUCT.name} Support] Message from {sender_name}"

    plain_body = f"From: {sender_name} <{sender_email}>\nSubject: {subject or '(no subject)'}\n\n{message}"
    html_body = f"""
    <div style="font-family: sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; background: #1a1f26; color: #e6edf3; border-radius: 8px;">
      <h3 style="color: #58a6ff; margin-top: 0;">Support Request</h3>
      <p style="color: #8b949e; margin: 4px 0;"><strong>From:</strong> {html.escape(sender_name)} &lt;{html.escape(sender_email)}&gt;</p>
      <p style="color: #8b949e; margin: 4px 0;"><strong>Subject:</strong> {html.escape(subject) or '(no subject)'}</p>
      <hr style="border: none; border-top: 1px solid #30363d; margin: 16px 0;">
      <div style="white-space: pre-wrap; line-height: 1.6;">{html.escape(message)}</div>
    </div>
    """

    msg = MIMEMultipart("alternative")
    msg["From"] = SMTP_SENDER
    msg["To"] = SUPPORT_EMAIL
    msg["Reply-To"] = sender_email
    msg["Subject"] = email_subject
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        await aiosmtplib.send(
            msg,
            hostname=SMTP_HOST,
            port=SMTP_PORT,
            username=SMTP_USERNAME,
            password=SMTP_PASSWORD,
            start_tls=True,
        )
    except Exception:
        return JSONResponse({"error": "Failed to send message. Please try again later."}, status_code=500)

    rate_support[sender_email] = timestamps + [now]
    return {"sent": True}


@app.get("/health")
async def health():
    return {"status": "ok", "user_count": count_users()}


# ── Internal: blocked accounts ───────────────────────────────────────────────
#
# For the gateway only. This service answers on a public address, so the token
# is the only protection: unset means closed, and an admin's cookie does not
# open these routes (blocking goes through the gateway, which records it).

# Any key the gateway may use, not only "u12". Capitals are refused: a block
# stored under another spelling would silently hit nobody.
_BLOCK_KEY_RE = re.compile(r"[a-z0-9._-]{1,128}")


def _require_gateway(request: Request) -> Response | None:
    given = request.headers.get("Authorization", "")
    # Compared as bytes: compare_digest raises on a non-ASCII str.
    if KB_GATE_TOKEN and secrets.compare_digest(
            given.encode(), f"Bearer {KB_GATE_TOKEN}".encode()):
        return None
    return JSONResponse({"error": "not authenticated"}, status_code=401)


@app.get("/internal/user-blocks", include_in_schema=False)
async def internal_list_blocks(request: Request):
    err = _require_gateway(request)
    if err:
        return err
    conn = get_db()
    try:
        rows = conn.execute("SELECT user_key FROM user_blocks ORDER BY user_key").fetchall()
    finally:
        conn.close()
    return JSONResponse({"blocked": [r["user_key"] for r in rows]})


@app.put("/internal/user-blocks/{key}", include_in_schema=False)
async def internal_set_block(key: str, request: Request):
    err = _require_gateway(request)
    if err:
        return err
    try:
        body = await request.json()
    except ValueError:
        body = None
    blocked = body.get("blocked") if isinstance(body, dict) else None
    if not isinstance(blocked, bool) or not _BLOCK_KEY_RE.fullmatch(key):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    ended = set_blocked(key, blocked)
    log.info("user %s %s, %d session(s) ended", key, "blocked" if blocked else "unblocked", ended)
    return JSONResponse({"user_key": key, "blocked": blocked, "sessions_ended": ended})


# ── Admin helpers ────────────────────────────────────────────────────────────

def _require_admin(request: Request) -> tuple[dict | None, Response | None]:
    """Resolve the current session to an admin user, or return an error response."""
    cookie = request.cookies.get("munin_session")
    if not cookie:
        return None, JSONResponse({"error": "not authenticated"}, status_code=401)
    session = validate_session(cookie)
    if not session:
        return None, JSONResponse({"error": "invalid session"}, status_code=401)
    user = lookup_user(session["email"])
    if not user or user["role"] != "admin":
        return None, JSONResponse({"error": "forbidden"}, status_code=403)
    return user, None


def _user_row_to_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    emails = [
        r["email"]
        for r in conn.execute(
            "SELECT email FROM user_emails WHERE user_id = ? ORDER BY is_primary DESC, email ASC",
            (row["id"],),
        ).fetchall()
    ]
    primary_row = conn.execute(
        "SELECT email FROM user_emails WHERE user_id = ? AND is_primary = 1",
        (row["id"],),
    ).fetchone()
    # Every group the user belongs to, primary first, then by slug. The
    # primary is listed even if a stray row left it out of group_members.
    groups = [
        r["group_slug"]
        for r in conn.execute(
            "SELECT group_slug FROM group_members WHERE user_id = ? ORDER BY group_slug",
            (row["id"],),
        ).fetchall()
    ]
    primary_group = row["research_group"]
    if primary_group:
        groups = [primary_group] + [g for g in groups if g != primary_group]
    return {
        "id": row["id"],
        "first_name": row["first_name"] or "",
        "last_name": row["last_name"] or "",
        "name": _compose_name(row["first_name"], row["last_name"]),
        "role": row["role"],
        "group": row["research_group"],
        "groups": groups,
        "username": row["username"],
        "emails": emails,
        "primary_email": primary_row["email"] if primary_row else (emails[0] if emails else None),
        # The account key all user data is stored under; fixed for good.
        "identity_email": row["identity_email"] if "identity_email" in row.keys() else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _is_last_admin(conn: sqlite3.Connection, user_id: int) -> bool:
    """True if no other admin could still sign in. A blocked admin does not
    count: only a working admin can lift a block."""
    return conn.execute(
        "SELECT 1 FROM users WHERE role = 'admin' AND id != ? "
        "AND 'u' || id NOT IN (SELECT user_key FROM user_blocks) LIMIT 1", (user_id,)
    ).fetchone() is None


def _touch_user(conn: sqlite3.Connection, user_id: int):
    conn.execute(
        "UPDATE users SET updated_at = ? WHERE id = ?",
        (datetime.now(timezone.utc).isoformat(), user_id),
    )


def _group_members(conn: sqlite3.Connection, slug: str) -> list[dict]:
    """Return the member list for a group (full user dicts), ordered by name."""
    rows = conn.execute(
        f"""
        SELECT {_USERS_SELECT_COLUMNS}
          FROM users u
          JOIN group_members gm ON gm.user_id = u.id
         WHERE gm.group_slug = ?
         ORDER BY LOWER(u.last_name), LOWER(u.first_name)
        """,
        (slug,),
    ).fetchall()
    return [_user_row_to_dict(conn, r) for r in rows]


# ── Admin: users ─────────────────────────────────────────────────────────────

_USERS_SELECT_COLUMNS = (
    "id, first_name, last_name, role, research_group, username, "
    "identity_email, created_at, updated_at"
)


@app.get("/admin/users")
async def admin_list_users(request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    rows = conn.execute(
        f"SELECT {_USERS_SELECT_COLUMNS} "
        "FROM users "
        "ORDER BY LOWER(last_name), LOWER(first_name)"
    ).fetchall()
    users = [_user_row_to_dict(conn, r) for r in rows]
    conn.close()
    return JSONResponse({"users": users})


@app.post("/admin/users")
async def admin_create_user(request: Request):
    _, err = _require_admin(request)
    if err:
        return err

    body = await request.json()
    first_name = (body.get("first_name") or "").strip()
    last_name_raw = (body.get("last_name") or "").strip()
    last_name = last_name_raw or None
    email = (body.get("email") or "").strip().lower()
    role = (body.get("role") or "user").strip()
    group = body.get("group")
    if group is not None:
        group = group.strip() or None
    username = body.get("username")
    if username is not None:
        username = username.strip() or None

    if not first_name:
        return JSONResponse({"error": "first_name is required"}, status_code=400)
    if not email or "@" not in email:
        return JSONResponse({"error": "valid email is required"}, status_code=400)
    if role not in ("user", "group_leader", "admin"):
        return JSONResponse({"error": "role must be user, group_leader, or admin"}, status_code=400)

    conn = get_db()
    try:
        if _email_owner(conn, email) is not None:
            return JSONResponse({"error": "email already in use"}, status_code=409)

        if group is not None:
            grp = conn.execute(
                "SELECT slug FROM groups WHERE slug = ?", (group,)
            ).fetchone()
            if not grp:
                return JSONResponse({"error": f"group '{group}' does not exist"}, status_code=400)

        user_id = _insert_user(
            conn,
            first_name=first_name,
            last_name=last_name,
            role=role,
            research_group=group,
            username=username,
        )
        _attach_email(conn, user_id, email, is_primary=True)
        conn.commit()

        row = conn.execute(
            f"SELECT {_USERS_SELECT_COLUMNS} FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        result = _user_row_to_dict(conn, row)
    finally:
        conn.close()
    return JSONResponse(result, status_code=201)


@app.patch("/admin/users/{user_id}")
async def admin_update_user(user_id: int, request: Request):
    admin, err = _require_admin(request)
    if err:
        return err

    body = await request.json()
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not row:
            return JSONResponse({"error": "user not found"}, status_code=404)

        updates: list[tuple[str, object]] = []
        if "first_name" in body:
            first = (body.get("first_name") or "").strip()
            if not first:
                return JSONResponse(
                    {"error": "first_name cannot be empty"}, status_code=400
                )
            updates.append(("first_name", first))
        if "last_name" in body:
            last_raw = (body.get("last_name") or "").strip()
            # Empty string clears the column to NULL; we never block on
            # last_name being missing because the whitelist seed leaves
            # ~30 rows blank by design.
            updates.append(("last_name", last_raw or None))
        if "role" in body:
            role = (body.get("role") or "").strip()
            if role not in ("user", "group_leader", "admin"):
                return JSONResponse({"error": "invalid role"}, status_code=400)
            # Demoting the last admin is forbidden.
            if row["role"] == "admin" and role != "admin" and _is_last_admin(conn, user_id):
                return JSONResponse(
                    {"error": "cannot demote the last admin"}, status_code=409
                )
            updates.append(("role", role))
        if "group" in body:
            grp = body.get("group")
            if grp is not None:
                grp = grp.strip() or None
                if grp is not None:
                    exists = conn.execute(
                        "SELECT slug FROM groups WHERE slug = ?", (grp,)
                    ).fetchone()
                    if not exists:
                        return JSONResponse(
                            {"error": f"group '{grp}' does not exist"}, status_code=400
                        )
            updates.append(("research_group", grp))
        if "username" in body:
            uname = body.get("username")
            if uname is not None:
                uname = uname.strip() or None
            updates.append(("username", uname))

        if not updates:
            return JSONResponse({"error": "no fields to update"}, status_code=400)

        now = datetime.now(timezone.utc).isoformat()
        set_clause = ", ".join(f"{col} = ?" for col, _ in updates) + ", updated_at = ?"
        params = [v for _, v in updates] + [now, user_id]
        conn.execute(f"UPDATE users SET {set_clause} WHERE id = ?", params)
        # Setting a primary group also enrolls the user in it (the Groups
        # page manages full membership; the Users tab sets the primary).
        # Multi-group: we never strip existing memberships here.
        if "group" in body and grp:
            conn.execute(
                "INSERT OR IGNORE INTO group_members (group_slug, user_id, added_at) "
                "VALUES (?, ?, ?)",
                (grp, user_id, now),
            )
        conn.commit()

        row = conn.execute(
            f"SELECT {_USERS_SELECT_COLUMNS} FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        result = _user_row_to_dict(conn, row)
    finally:
        conn.close()
    return JSONResponse(result)


@app.delete("/admin/users/{user_id}")
async def admin_delete_user(user_id: int, request: Request):
    admin, err = _require_admin(request)
    if err:
        return err

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not row:
            return JSONResponse({"error": "user not found"}, status_code=404)
        if row["id"] == admin["id"]:
            return JSONResponse({"error": "cannot delete yourself"}, status_code=409)
        if row["role"] == "admin" and _is_last_admin(conn, user_id):
            return JSONResponse({"error": "cannot delete the last admin"}, status_code=409)

        # Capture emails first so we can invalidate sessions.
        email_rows = conn.execute(
            "SELECT email FROM user_emails WHERE user_id = ?", (user_id,)
        ).fetchall()
        emails = [r["email"] for r in email_rows]

        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        # user_emails rows cascade via FK.
        for em in emails:
            conn.execute("DELETE FROM sessions WHERE email = ?", (em,))
        conn.commit()
    finally:
        conn.close()
    return Response(status_code=204)


# ── Email address changes (shared by admin and self-service) ────────────────

MAX_EMAILS_PER_USER = 5


def _remove_email(conn: sqlite3.Connection, user_id: int, email: str) -> tuple[int, str] | None:
    """Detach an address from a user. Returns (status, error) or None on
    success. Signs that address's sessions out; removing the primary
    promotes the next address (alphabetical). The account key
    (identity_email) is untouched, so no data moves."""
    row = conn.execute(
        "SELECT is_primary FROM user_emails WHERE user_id = ? AND email = ?",
        (user_id, email),
    ).fetchone()
    if not row:
        return 404, "email not found for user"
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM user_emails WHERE user_id = ?", (user_id,)
    ).fetchone()["n"]
    if n <= 1:
        return 409, "cannot remove the last email of a user"
    conn.execute("DELETE FROM user_emails WHERE email = ?", (email,))
    conn.execute("DELETE FROM sessions WHERE email = ?", (email,))
    if row["is_primary"]:
        nxt = conn.execute(
            "SELECT email FROM user_emails WHERE user_id = ? ORDER BY email ASC LIMIT 1",
            (user_id,),
        ).fetchone()
        conn.execute("UPDATE user_emails SET is_primary = 1 WHERE email = ?", (nxt["email"],))
    _touch_user(conn, user_id)
    return None


def _make_primary(conn: sqlite3.Connection, user_id: int, email: str) -> tuple[int, str] | None:
    """Make an address the user's primary (display and mail only)."""
    row = conn.execute(
        "SELECT 1 FROM user_emails WHERE user_id = ? AND email = ?", (user_id, email)
    ).fetchone()
    if not row:
        return 404, "email not found for user"
    conn.execute("UPDATE user_emails SET is_primary = 0 WHERE user_id = ?", (user_id,))
    conn.execute("UPDATE user_emails SET is_primary = 1 WHERE email = ?", (email,))
    _touch_user(conn, user_id)
    return None


# ── Admin: user emails ───────────────────────────────────────────────────────

@app.post("/admin/users/{user_id}/emails")
async def admin_add_email(user_id: int, request: Request):
    _, err = _require_admin(request)
    if err:
        return err

    body = await request.json()
    email = (body.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return JSONResponse({"error": "valid email is required"}, status_code=400)

    conn = get_db()
    try:
        user_row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user_row:
            return JSONResponse({"error": "user not found"}, status_code=404)
        if _email_owner(conn, email) is not None:
            return JSONResponse({"error": "email already in use"}, status_code=409)

        _attach_email(conn, user_id, email, is_primary=False)
        _touch_user(conn, user_id)
        conn.commit()

        row = conn.execute(
            f"SELECT {_USERS_SELECT_COLUMNS} FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        result = _user_row_to_dict(conn, row)
    finally:
        conn.close()
    return JSONResponse(result, status_code=201)


@app.delete("/admin/users/{user_id}/emails/{email}")
async def admin_remove_email(user_id: int, email: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err

    email = email.strip().lower()
    conn = get_db()
    try:
        failed = _remove_email(conn, user_id, email)
        if failed:
            return JSONResponse({"error": failed[1]}, status_code=failed[0])
        conn.commit()
        urow = conn.execute(
            f"SELECT {_USERS_SELECT_COLUMNS} FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        result = _user_row_to_dict(conn, urow)
    finally:
        conn.close()
    return JSONResponse(result)


@app.put("/admin/users/{user_id}/emails/{email}/primary")
async def admin_set_primary_email(user_id: int, email: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err

    email = email.strip().lower()
    conn = get_db()
    try:
        failed = _make_primary(conn, user_id, email)
        if failed:
            return JSONResponse({"error": failed[1]}, status_code=failed[0])
        conn.commit()

        urow = conn.execute(
            f"SELECT {_USERS_SELECT_COLUMNS} FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        result = _user_row_to_dict(conn, urow)
    finally:
        conn.close()
    return JSONResponse(result)


# ── Admin: groups ────────────────────────────────────────────────────────────

@app.get("/admin/groups")
async def admin_list_groups(request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    rows = conn.execute(
        """
        SELECT g.slug, g.display_name, g.created_at, g.updated_at,
               (SELECT COUNT(*) FROM group_members gm WHERE gm.group_slug = g.slug) AS member_count
          FROM groups g
         ORDER BY LOWER(g.display_name) ASC
        """
    ).fetchall()
    conn.close()
    return JSONResponse({
        "groups": [
            {
                "slug": r["slug"],
                "display_name": r["display_name"],
                "member_count": r["member_count"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
    })


@app.post("/admin/groups")
async def admin_create_group(request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    body = await request.json()
    slug = (body.get("slug") or "").strip().lower()
    display_name = (body.get("display_name") or "").strip()
    if not slug or " " in slug or not slug.replace("-", "").replace("_", "").isalnum():
        return JSONResponse(
            {"error": "slug must be lowercase alphanumeric (hyphens/underscores allowed)"},
            status_code=400,
        )
    if not display_name:
        return JSONResponse({"error": "display_name is required"}, status_code=400)
    conn = get_db()
    try:
        existing = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if existing:
            return JSONResponse({"error": "group already exists"}, status_code=409)
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO groups (slug, display_name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (slug, display_name, now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(
        {"slug": slug, "display_name": display_name, "member_count": 0,
         "created_at": now, "updated_at": now},
        status_code=201,
    )


@app.patch("/admin/groups/{slug}")
async def admin_update_group(slug: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    body = await request.json()
    display_name = body.get("display_name")
    if display_name is None or not display_name.strip():
        return JSONResponse({"error": "display_name is required"}, status_code=400)
    display_name = display_name.strip()

    conn = get_db()
    try:
        row = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return JSONResponse({"error": "group not found"}, status_code=404)
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "UPDATE groups SET display_name = ?, updated_at = ? WHERE slug = ?",
            (display_name, now, slug),
        )
        conn.commit()
        member_count = conn.execute(
            "SELECT COUNT(*) AS n FROM group_members WHERE group_slug = ?", (slug,)
        ).fetchone()["n"]
        created_at = conn.execute(
            "SELECT created_at FROM groups WHERE slug = ?", (slug,)
        ).fetchone()["created_at"]
    finally:
        conn.close()
    return JSONResponse({
        "slug": slug,
        "display_name": display_name,
        "member_count": member_count,
        "created_at": created_at,
        "updated_at": now,
    })


@app.delete("/admin/groups/{slug}")
async def admin_delete_group(slug: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    try:
        row = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return JSONResponse({"error": "group not found"}, status_code=404)
        member_count = conn.execute(
            "SELECT COUNT(*) AS n FROM group_members WHERE group_slug = ?", (slug,)
        ).fetchone()["n"]
        if member_count > 0:
            return JSONResponse(
                {"error": f"group has {member_count} member(s); reassign before deleting"},
                status_code=409,
            )
        conn.execute("DELETE FROM groups WHERE slug = ?", (slug,))
        conn.commit()
    finally:
        conn.close()
    return Response(status_code=204)


# ── Admin: group membership ──────────────────────────────────────────────────

@app.get("/admin/groups/{slug}/members")
async def admin_list_group_members(slug: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    try:
        grp = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if not grp:
            return JSONResponse({"error": "group not found"}, status_code=404)
        members = _group_members(conn, slug)
    finally:
        conn.close()
    return JSONResponse({"members": members})


@app.post("/admin/groups/{slug}/members")
async def admin_add_group_member(slug: str, request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    body = await request.json()
    user_id = body.get("user_id")
    if user_id is None:
        return JSONResponse({"error": "user_id is required"}, status_code=400)
    conn = get_db()
    try:
        grp = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if not grp:
            return JSONResponse({"error": "group not found"}, status_code=404)
        urow = conn.execute(
            "SELECT id, research_group FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not urow:
            return JSONResponse({"error": "user not found"}, status_code=404)

        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO group_members (group_slug, user_id, added_at) "
            "VALUES (?, ?, ?)",
            (slug, user_id, now),
        )
        # A user's first group becomes their primary group (the single
        # value used for upload attribution and the X-Munin-Group header).
        if not urow["research_group"]:
            conn.execute(
                "UPDATE users SET research_group = ?, updated_at = ? WHERE id = ?",
                (slug, now, user_id),
            )
        else:
            _touch_user(conn, user_id)
        conn.commit()
        members = _group_members(conn, slug)
    finally:
        conn.close()
    return JSONResponse({"members": members}, status_code=201)


@app.delete("/admin/groups/{slug}/members/{user_id}")
async def admin_remove_group_member(slug: str, user_id: int, request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    try:
        grp = conn.execute("SELECT slug FROM groups WHERE slug = ?", (slug,)).fetchone()
        if not grp:
            return JSONResponse({"error": "group not found"}, status_code=404)
        membership = conn.execute(
            "SELECT user_id FROM group_members WHERE group_slug = ? AND user_id = ?",
            (slug, user_id),
        ).fetchone()
        if not membership:
            return JSONResponse(
                {"error": "user is not a member of this group"}, status_code=404
            )

        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "DELETE FROM group_members WHERE group_slug = ? AND user_id = ?",
            (slug, user_id),
        )
        # If we just removed the user's primary group, repoint it to
        # another remaining membership (oldest first), or NULL.
        urow = conn.execute(
            "SELECT research_group FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if urow and urow["research_group"] == slug:
            nxt = conn.execute(
                "SELECT group_slug FROM group_members WHERE user_id = ? "
                "ORDER BY added_at ASC, group_slug ASC LIMIT 1",
                (user_id,),
            ).fetchone()
            conn.execute(
                "UPDATE users SET research_group = ?, updated_at = ? WHERE id = ?",
                (nxt["group_slug"] if nxt else None, now, user_id),
            )
        else:
            _touch_user(conn, user_id)
        conn.commit()
        members = _group_members(conn, slug)
    finally:
        conn.close()
    return JSONResponse({"members": members})


# ── Admin: exports ───────────────────────────────────────────────────────────

@app.get("/admin/check-role")
async def admin_check_role(request: Request, email: str = ""):
    """Internal role lookup used by the tusd hook-service KB gate.

    Auth: bearer token matching KB_GATE_TOKEN OR an admin session
    cookie. `email` may be a sign-in address or a user key ("u12"; the
    gateway resolves API-key owners this way). Returns the user key,
    primary address, name, role, primary group, all groups (each with the
    key that sharing rights name) + allowed_kb_contribution boolean.
    """
    auth_header = request.headers.get("Authorization", "")
    token_ok = (
        KB_GATE_TOKEN
        and auth_header.startswith("Bearer ")
        and secrets.compare_digest(auth_header[7:], KB_GATE_TOKEN)
    )
    if not token_ok:
        _, err = _require_admin(request)
        if err:
            return err

    email = (email or "").strip().lower()
    if not email:
        return JSONResponse({"error": "email query param required"}, status_code=400)

    user = lookup_user(email)
    if not user:
        return JSONResponse(
            {
                "email": email,
                "role": None,
                "group": None,
                "allowed_kb_contribution": False,
            },
            status_code=404,
        )
    # Admins may always contribute; group leaders must be assigned to a
    # research group (their uploads are attributed to that group).
    allowed = user["role"] == "admin" or (
        user["role"] == "group_leader" and bool(user["group"])
    )
    return JSONResponse({
        "user": user["key"],
        "email": user["primary_email"],
        "name": user["name"],
        "role": user["role"],
        "group": user["group"],
        "groups": user_groups(user["id"]),
        "allowed_kb_contribution": allowed,
    })


@app.get("/admin/contributors.yaml")
async def admin_export_contributors_yaml(request: Request):
    """Cluster-compatible YAML emission.

    Accepts either an admin session cookie (for browser inspection) OR
    a bearer token matching CONTRIBUTORS_SYNC_TOKEN (used by the cluster
    poll-sync). Returns text/yaml.
    """
    # Bearer token path takes precedence so the cluster doesn't need a session.
    auth_header = request.headers.get("Authorization", "")
    token_ok = (
        CONTRIBUTORS_SYNC_TOKEN
        and auth_header.startswith("Bearer ")
        and secrets.compare_digest(auth_header[7:], CONTRIBUTORS_SYNC_TOKEN)
    )
    if not token_ok:
        _, err = _require_admin(request)
        if err:
            return err

    body = emit_contributors_yaml()
    return Response(content=body, media_type="text/yaml; charset=utf-8")


@app.get("/admin/users.csv")
async def admin_export_users_csv(request: Request):
    _, err = _require_admin(request)
    if err:
        return err
    conn = get_db()
    rows = conn.execute(
        """
        SELECT u.first_name, u.last_name, u.role, ue.email
          FROM users u
          JOIN user_emails ue ON ue.user_id = u.id AND ue.is_primary = 1
         ORDER BY LOWER(u.last_name), LOWER(u.first_name)
        """
    ).fetchall()
    conn.close()
    # Same field order and quoting style as whitelist.csv. Commas
    # inside a name are replaced with spaces so the line stays a
    # 4-column CSV without a quoting layer.
    lines = ["email,first_name,last_name,role"]
    for r in rows:
        first = (r["first_name"] or "").replace(",", " ")
        last = (r["last_name"] or "").replace(",", " ")
        lines.append(f"{r['email']},{first},{last},{r['role']}")
    body = "\n".join(lines) + "\n"
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="munin-users.csv"'},
    )
