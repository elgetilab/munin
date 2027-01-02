"""
Chat persistence store (SQLite + FTS5) for the Munin retrieval service.

Schema: two tables (`conversations`, `messages`) + an FTS5 virtual table
(`messages_fts`) synced via triggers. All access is async via aiosqlite.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

import aiosqlite

logger = logging.getLogger(__name__)

# Schema version of chats.db, kept in PRAGMA user_version (0: before 1.1.0).
# Raise it with every schema change, together with the migration in init_db.
SCHEMA_VERSION = 7
CHATS_DB_PATH = os.getenv("CHATS_DB_PATH", "/data/chats.db")

# How long a write waits for another process's lock (the eval instance or a
# maintenance script share this file). sqlite3's default is 5 s.
BUSY_TIMEOUT_S = float(os.getenv("CHATS_DB_BUSY_TIMEOUT_S", "15"))

_db: Optional[aiosqlite.Connection] = None


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _row_to_dict(row: aiosqlite.Row | None) -> Optional[dict]:
    return dict(row) if row is not None else None


def _parse_json(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _message_row_to_dict(row: aiosqlite.Row) -> dict:
    # attachments column was added after the initial schema (§5). Older
    # rows simply don't have the key; we surface None in that case so
    # callers can treat "missing" and "null" the same way.
    try:
        attachments = _parse_json(row["attachments"])
    except (IndexError, KeyError):
        attachments = None
    # persona column was added after the initial schema (persona-switch
    # tracking). Older rows lack the key; surface None.
    try:
        persona = row["persona"]
    except (IndexError, KeyError):
        persona = None
    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "thinking": row["thinking"],
        "tool_calls": _parse_json(row["tool_calls"]),
        "rag_context": _parse_json(row["rag_context"]),
        "attachments": attachments,
        "created_at": row["created_at"],
        "token_count": row["token_count"],
        "index_in_conversation": row["index_in_conversation"],
        "persona": persona,
    }


async def init_db() -> aiosqlite.Connection:
    """Initialize the chat database (schema + indexes + FTS triggers)."""
    global _db
    if _db is not None:
        return _db

    parent = os.path.dirname(CHATS_DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)

    _db = await aiosqlite.connect(CHATS_DB_PATH, timeout=BUSY_TIMEOUT_S)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA foreign_keys=ON")

    await _db.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            title TEXT,
            persona TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            summary TEXT,
            summary_through_index INTEGER,
            pinned INTEGER NOT NULL DEFAULT 0,
            pinned_at TEXT
        );

        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            index_in_conversation INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            thinking TEXT,
            tool_calls TEXT,
            rag_context TEXT,
            attachments TEXT,
            created_at TEXT NOT NULL,
            token_count INTEGER,
            persona TEXT,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_messages_conversation
            ON messages(conversation_id, index_in_conversation);

        CREATE INDEX IF NOT EXISTS idx_conversations_user
            ON conversations(user_email, updated_at DESC);

        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            conversation_id UNINDEXED,
            tokenize = 'porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS messages_fts_insert
        AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts (rowid, content, conversation_id)
            VALUES (new.rowid, new.content, new.conversation_id);
        END;

        CREATE TRIGGER IF NOT EXISTS messages_fts_delete
        AFTER DELETE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.rowid;
        END;

        CREATE TRIGGER IF NOT EXISTS messages_fts_update
        AFTER UPDATE OF content ON messages BEGIN
            UPDATE messages_fts SET content = new.content WHERE rowid = new.rowid;
        END;

        CREATE TABLE IF NOT EXISTS user_profiles (
            user_email TEXT PRIMARY KEY,
            about_me TEXT,
            response_format TEXT,
            default_persona TEXT,
            default_rag_sources TEXT,
            timezone TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            instructions TEXT,
            default_persona TEXT,
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_projects_user
            ON projects(user_email, archived, updated_at DESC);

        CREATE TABLE IF NOT EXISTS user_memory (
            user_email TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_email, key)
        );

        CREATE INDEX IF NOT EXISTS idx_user_memory_updated
            ON user_memory(user_email, updated_at DESC);

        -- P2 #25: auto-extracted memory proposals awaiting user
        -- accept/reject. Separate from user_memory so the LRU cap
        -- on accepted memories isn't competed against by pending
        -- ones, and so build_memory_block doesn't have to filter.
        CREATE TABLE IF NOT EXISTS proposed_memories (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            conversation_id TEXT,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            reason TEXT,
            proposed_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_proposed_memories_user
            ON proposed_memories(user_email, proposed_at DESC);

        -- P2 #25: keys the user explicitly rejected so the classifier
        -- doesn't re-propose them. Cap'd at 50/user with FIFO eviction.
        CREATE TABLE IF NOT EXISTS rejected_memory_keys (
            user_email TEXT NOT NULL,
            key TEXT NOT NULL,
            rejected_at TEXT NOT NULL,
            PRIMARY KEY (user_email, key)
        );

        CREATE INDEX IF NOT EXISTS idx_rejected_memory_keys_user
            ON rejected_memory_keys(user_email, rejected_at DESC);

        -- P2 #24 Phase 1: one plan per conversation. Items live as a
        -- JSON list in the `items` column (cap 20 items, 200 chars
        -- per title, 500 chars per notes — enforced at the store
        -- layer). Phase 2 columns (requires_approval, approved_at,
        -- approval_mode) are declared upfront with safe defaults so
        -- the gate can be added without a second migration.
        CREATE TABLE IF NOT EXISTS conversation_plans (
            conversation_id   TEXT PRIMARY KEY,
            user_email        TEXT NOT NULL,
            items             TEXT NOT NULL,
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL,
            requires_approval INTEGER NOT NULL DEFAULT 0,
            approved_at       TEXT,
            approval_mode     TEXT NOT NULL DEFAULT 'each',
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_conversation_plans_user
            ON conversation_plans(user_email, updated_at DESC);

        CREATE TABLE IF NOT EXISTS artifacts (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            user_email TEXT NOT NULL,
            title TEXT NOT NULL,
            content_type TEXT NOT NULL,
            language TEXT,
            latest_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        -- Source ledger (source_ledger.py): the ids the model cites by.
        CREATE TABLE IF NOT EXISTS conversation_sources (
            conversation_id TEXT NOT NULL,
            sid             TEXT NOT NULL,
            kind            TEXT NOT NULL,
            key             TEXT NOT NULL,
            record          TEXT NOT NULL,
            first_turn      INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (conversation_id, sid),
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_artifacts_conversation
            ON artifacts(conversation_id, updated_at DESC);

        CREATE TABLE IF NOT EXISTS artifact_versions (
            artifact_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            content TEXT NOT NULL,
            change_summary TEXT,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            PRIMARY KEY (artifact_id, version),
            FOREIGN KEY (artifact_id) REFERENCES artifacts(id) ON DELETE CASCADE
        );

        -- Schema 2: calls of external tools that need the user's approval
        -- (action_store.py, ADR 0007).
        CREATE TABLE IF NOT EXISTS pending_actions (
            id                TEXT PRIMARY KEY,
            user_email        TEXT NOT NULL,
            conversation_id   TEXT NOT NULL,
            message_id        TEXT NOT NULL,     -- the answer with the card
            position          INTEGER NOT NULL,
            tool_call_id      TEXT NOT NULL,
            tool              TEXT NOT NULL,
            persona           TEXT,              -- routed profile of that turn
            arguments         TEXT NOT NULL,     -- canonical JSON
            args_hash         TEXT NOT NULL,
            preview           TEXT NOT NULL,     -- canonical JSON {target, old, new}
            status            TEXT NOT NULL,
            result            TEXT,
            error             TEXT,              -- one sentence for the user
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL,
            expires_at        TEXT NOT NULL,
            decided_at        TEXT,
            finished_at       TEXT,
            deadline_at       TEXT,              -- running: after this the runner is gone
            result_message_id TEXT,              -- set once the model was told
            own_model_only    INTEGER NOT NULL DEFAULT 0, -- schema 7: so is the turn after it
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_pending_actions_conversation
            ON pending_actions(conversation_id, status);

        -- Schema 3: uploaded documents (document_access.py, ADR 0014).
        CREATE TABLE IF NOT EXISTS documents (
            id              TEXT PRIMARY KEY,   -- doc_<12 hex>
            user_email      TEXT NOT NULL,      -- owner: the account key
            filename        TEXT NOT NULL,
            conversation_id TEXT,               -- as sent with the upload, never a reason for a right
            project_id      TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            deleted_at      TEXT,               -- set: gone for everybody. The row stays, so
                                                -- nothing that still runs can bring it back
            collection_id   TEXT                -- schema 4: whose readers may read it too
        );

        CREATE INDEX IF NOT EXISTS idx_documents_user
            ON documents(user_email, created_at DESC);

        -- Schema 4: collections of documents and who may read them (document_collections.py).
        CREATE TABLE IF NOT EXISTS collections (
            id              TEXT PRIMARY KEY,   -- col_<12 hex>
            user_email      TEXT NOT NULL,      -- owner: the account key
            name            TEXT NOT NULL,
            readers         TEXT NOT NULL DEFAULT '[]', -- JSON: "u12", "g3", "everyone". One value,
                                                -- so that merging two stores takes one side whole
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            deleted_at      TEXT
        );

        -- Schema 5: what contains text of a shared document (own_model.py). Only added to.
        CREATE TABLE IF NOT EXISTS shared_text (
            kind            TEXT NOT NULL,      -- chat | document | user | own_only (a chat
                                                -- with a request for our own model only)
            id              TEXT NOT NULL,
            user_email      TEXT NOT NULL,      -- who got it: the account key
            at              TEXT NOT NULL,
            PRIMARY KEY (kind, id)
        );
        CREATE INDEX IF NOT EXISTS idx_shared_text_user ON shared_text(user_email);

        -- Schema 6: a copy of the gateway's list of blocked users (user_blocks.py).
        CREATE TABLE IF NOT EXISTS user_blocks (
            user_key        TEXT PRIMARY KEY,
            at              TEXT NOT NULL
        );
        """
    )

    # Additive migrations for DBs created before columns were introduced.
    # SQLite's CREATE TABLE IF NOT EXISTS won't add new columns to an
    # existing table, so we inspect PRAGMA table_info and ALTER TABLE for
    # anything missing. Idempotent across restarts.
    cur = await _db.execute("PRAGMA table_info(conversations)")
    existing_cols = {row["name"] for row in await cur.fetchall()}
    if "pinned" not in existing_cols:
        await _db.execute(
            "ALTER TABLE conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
        )
    if "pinned_at" not in existing_cols:
        await _db.execute(
            "ALTER TABLE conversations ADD COLUMN pinned_at TEXT"
        )
    if "project_id" not in existing_cols:
        await _db.execute(
            "ALTER TABLE conversations ADD COLUMN project_id TEXT"
        )
    # §28 follow-up: conversation-level `default_tags` so #tag chips
    # pinned on turn 1 stick through follow-up turns without the
    # frontend resubmitting. Stored as a JSON-serialised
    # list[{kind,value}]; NULL means no default.
    if "default_tags" not in existing_cols:
        await _db.execute(
            "ALTER TABLE conversations ADD COLUMN default_tags TEXT"
        )
    await _db.execute(
        "CREATE INDEX IF NOT EXISTS idx_conversations_pinned "
        "ON conversations(user_email, pinned DESC, updated_at DESC)"
    )
    await _db.execute(
        "CREATE INDEX IF NOT EXISTS idx_conversations_project "
        "ON conversations(user_email, project_id, updated_at DESC)"
    )

    # §22 Stage C: unify sandbox-generated artifacts with the
    # model-written ones by adding source/filename/external_url
    # columns to the existing artifacts table. Sandbox rows carry
    # source='sandbox_generated' and point external_url at the
    # existing /api/artifacts/{cid}/{aid} proxy endpoint.
    cur = await _db.execute("PRAGMA table_info(artifacts)")
    artifact_cols = {row["name"] for row in await cur.fetchall()}
    if "source" not in artifact_cols:
        await _db.execute(
            "ALTER TABLE artifacts ADD COLUMN source TEXT NOT NULL "
            "DEFAULT 'model_written'"
        )
    if "filename" not in artifact_cols:
        await _db.execute(
            "ALTER TABLE artifacts ADD COLUMN filename TEXT"
        )
    if "external_url" not in artifact_cols:
        await _db.execute(
            "ALTER TABLE artifacts ADD COLUMN external_url TEXT"
        )

    # Multimodal attachments metadata (§5). JSON list of
    # {document_id, filename, content_type} per message. Nullable.
    cur = await _db.execute("PRAGMA table_info(messages)")
    message_cols = {row["name"] for row in await cur.fetchall()}
    if "attachments" not in message_cols:
        await _db.execute(
            "ALTER TABLE messages ADD COLUMN attachments TEXT"
        )
    # Per-message authoring persona (persona-switch tracking). Nullable;
    # pre-migration rows stay NULL and are treated as "unattributed" so
    # context assembly injects no handoff marker for legacy history.
    if "persona" not in message_cols:
        await _db.execute(
            "ALTER TABLE messages ADD COLUMN persona TEXT"
        )

    cur = await _db.execute("PRAGMA table_info(documents)")
    if "collection_id" not in {row["name"] for row in await cur.fetchall()}:
        await _db.execute("ALTER TABLE documents ADD COLUMN collection_id TEXT")
    await _db.execute(
        "CREATE INDEX IF NOT EXISTS idx_documents_collection "
        "ON documents(collection_id) WHERE collection_id IS NOT NULL"
    )

    cur = await _db.execute("PRAGMA table_info(pending_actions)")
    if "own_model_only" not in {row["name"] for row in await cur.fetchall()}:
        await _db.execute("ALTER TABLE pending_actions ADD COLUMN own_model_only INTEGER NOT NULL DEFAULT 0")

    # One-off cleanup of proposals orphaned before delete_conversation started
    # removing them. Idempotent, and a no-op on every restart after the first.
    # This runs at startup rather than as a maintenance script because every
    # deployment carries the same latent rows and nobody will run a script on a
    # cluster they did not personally debug.
    #
    # Only rows whose parent is GONE. A NULL conversation_id is not an orphan,
    # it is a proposal that was never tied to a conversation, and deleting those
    # would silently discard live pending memories.
    await _db.execute(
        "DELETE FROM proposed_memories "
        "WHERE conversation_id IS NOT NULL "
        "  AND conversation_id NOT IN (SELECT id FROM conversations)"
    )

    cur = await _db.execute("PRAGMA user_version")
    found = (await cur.fetchone())[0]
    if found > SCHEMA_VERSION:
        # A rollback. Migrations only add, so older code keeps working.
        logger.warning("chats.db has schema %d, this version knows %d: a newer Munin "
                       "wrote it. Do not run older versions for long.", found, SCHEMA_VERSION)
    elif found < SCHEMA_VERSION:
        await _db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    await _db.commit()
    return _db


def is_open() -> bool:
    return _db is not None


async def get_db() -> aiosqlite.Connection:
    if _db is None:
        return await init_db()
    return _db


async def users_keyed_by_address() -> int:
    """Users whose chats are still stored under an e-mail address, as every
    install up to v1.0.0 did. scripts/upgrade.sh moves them to the account
    number; until then those people see an empty account. Scripts and
    benchmarks that send only an address count too."""
    db = await get_db()
    cur = await db.execute(
        "SELECT COUNT(DISTINCT user_email) AS n FROM conversations WHERE user_email LIKE '%@%'")
    return (await cur.fetchone())["n"]


async def close_db() -> None:
    global _db
    if _db is not None:
        await _db.close()
        _db = None


# ==============================================================================
# Write transactions
# ==============================================================================
# Every write goes through write_txn() (docs/agent-track/CHATDB-LOCK-PLAN.md).
# Before it, a write that failed after its first statement (a foreign-key
# error, a lock error, a cancelled task) left the shared connection inside an
# open transaction: the process held the database write lock until some later
# commit, which then also committed the failed unit's half. On 2026-11-16 a
# save for a deleted conversation did exactly that and blocked every other
# writer of chats.db for about 12 minutes.

_in_write: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "chat_store_in_write", default=False)
_write_lock: Optional[asyncio.Lock] = None
_write_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_write_lock() -> asyncio.Lock:
    """One lock per event loop (tests run several loops in one process)."""
    global _write_lock, _write_lock_loop
    loop = asyncio.get_running_loop()
    if _write_lock is None or _write_lock_loop is not loop:
        _write_lock, _write_lock_loop = asyncio.Lock(), loop
    return _write_lock


def _is_lock_error(e: BaseException) -> bool:
    msg = str(e).lower()
    return isinstance(e, aiosqlite.OperationalError) and ("locked" in msg or "busy" in msg)


async def _begin_immediate(db: aiosqlite.Connection) -> None:
    """BEGIN IMMEDIATE: take the write lock now, not at the first INSERT.

    The busy timeout covers a lock held by another process. It does not
    cover a stale snapshot: another coroutine's half-read cursor on this
    connection pins an old read snapshot, and SQLite then refuses the write
    lock at once. That cursor goes away when its coroutine moves on, so a
    lock error that came back quickly is retried after yielding.
    """
    if db.in_transaction:
        # Only an unconverted write path can leave this; end it rather than
        # write on top of someone else's half-done unit.
        logger.warning("chats.db connection was left in a transaction; rolling it back")
        await db.rollback()
    deadline = time.monotonic() + BUSY_TIMEOUT_S
    delay = 0.02
    while True:
        started = time.monotonic()
        try:
            await db.execute("BEGIN IMMEDIATE")
            return
        except asyncio.CancelledError:
            # The BEGIN still runs on aiosqlite's thread; the rollback is
            # queued behind it, so it always ends that transaction.
            with contextlib.suppress(Exception):
                await asyncio.shield(db.rollback())
            raise
        except aiosqlite.OperationalError as e:
            waited = time.monotonic() - started
            if not _is_lock_error(e) or waited >= 1.0 or time.monotonic() + delay > deadline:
                raise
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.5)


@contextlib.asynccontextmanager
async def write_txn() -> AsyncIterator[aiosqlite.Connection]:
    """One atomic write unit on the shared connection.

    Serialised per process (so two coroutines' statements never share a
    transaction), started with BEGIN IMMEDIATE, committed on success and
    rolled back on ANY exception, cancellation included. A write unit that
    calls another (a store function inside a store function) joins the
    outer transaction. Put the unit's own reads inside the block too, so
    they see the state the write lock protects.
    """
    db = await get_db()
    if _in_write.get():
        yield db
        return
    async with _get_write_lock():
        await _begin_immediate(db)
        token = _in_write.set(True)
        try:
            yield db
        except BaseException:
            try:
                # shield: a second cancel must not skip the rollback
                await asyncio.shield(db.rollback())
            except Exception as e:  # pragma: no cover - logged, original error wins
                logger.warning("chats.db rollback failed: %s", e)
            raise
        else:
            try:
                await db.commit()
            except BaseException:
                with contextlib.suppress(Exception):
                    await asyncio.shield(db.rollback())
                raise
        finally:
            _in_write.reset(token)


# ==============================================================================
# Conversations
# ==============================================================================

async def create_conversation(
    user_email: str,
    persona: str,
    title: Optional[str] = None,
    default_tags: Optional[list[dict]] = None,
) -> dict:
    async with write_txn() as db:
        cid = str(uuid.uuid4())
        now = _iso_now()
        # §28 follow-up: persist the first request's #tag chips so
        # subsequent turns fall back to them when the frontend omits
        # `tags`. An explicit empty list and None both store as NULL
        # (= no default).
        default_tags_json = (
            json.dumps(default_tags) if default_tags else None
        )
        await db.execute(
            """
            INSERT INTO conversations
                (id, user_email, title, persona, created_at, updated_at,
                 summary, summary_through_index, default_tags)
            VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (cid, user_email, title, persona, now, now, default_tags_json),
        )
        return {
            "id": cid,
            "user_email": user_email,
            "title": title,
            "persona": persona,
            "created_at": now,
            "updated_at": now,
            "summary": None,
            "summary_through_index": None,
            "default_tags": default_tags or None,
            "message_count": 0,
            "preview": None,
        }


_UNFILED_SENTINEL = "__unfiled__"

# "quoted phrase" or a run of non-space characters.
_FTS_TOKEN_RE = re.compile(r'"([^"]*)"|(\S+)')
_FTS_DROPPED_OPERATORS = {"AND", "NOT", "NEAR"}


def fts5_query(text: Optional[str]) -> str:
    """
    Turn free text into a safe FTS5 MATCH expression. Raw text is parsed
    as FTS5 syntax, so ``abc-3`` became ``abc NOT column:3`` and failed
    with "no such column: 3". Each token is quoted as a phrase (embedded
    quotes doubled), so hyphens, colons and parentheses are literal.
    Kept: implicit AND between terms, ``"quoted phrases"``, a bare ``OR``
    between two terms, and a trailing ``*`` for prefix match. Bare AND,
    NOT and NEAR are dropped. Returns "" when nothing searchable is left.
    A NUL byte is treated as a space: FTS5 ends a quoted string at NUL,
    which raised "unterminated string" (sidebar ``?search=a%00`` gave a 500).
    """
    if not text:
        return ""
    text = text.replace("\x00", " ")
    parts: list[str] = []
    for m in _FTS_TOKEN_RE.finditer(text):
        phrase, word = m.group(1), m.group(2)
        if phrase is not None:
            token, prefix = phrase, False
        elif word == "OR":
            if parts and parts[-1] != "OR":
                parts.append("OR")
            continue
        elif word in _FTS_DROPPED_OPERATORS:
            continue
        else:
            prefix = word.endswith("*")
            token = word.rstrip("*")
        if not any(ch.isalnum() for ch in token):
            continue
        parts.append('"' + token.replace('"', '""') + '"' + ("*" if prefix else ""))
    while parts and parts[-1] == "OR":
        parts.pop()
    return " ".join(parts)


async def get_conversations(
    user_email: str,
    limit: int = 20,
    offset: int = 0,
    persona: Optional[str] = None,
    search: Optional[str] = None,
    pinned_only: bool = False,
    project_id: Optional[str] = None,
) -> dict:
    """
    List a user's conversations with message_count and preview. Supports FTS5
    search across message content (matches any conversation containing a
    matching message). Pinned conversations float to the top of the listing;
    set ``pinned_only=True`` to limit the result to pinned rows. Set
    ``project_id`` to a concrete project id to list only that project's
    conversations, or to ``__unfiled__`` to list conversations with no
    project at all.
    """
    db = await get_db()

    where = ["c.user_email = ?"]
    params: list[Any] = [user_email]
    if persona:
        where.append("c.persona = ?")
        params.append(persona)
    if pinned_only:
        where.append("c.pinned = 1")
    if project_id == _UNFILED_SENTINEL:
        where.append("c.project_id IS NULL")
    elif project_id:
        where.append("c.project_id = ?")
        params.append(project_id)

    if search:
        search = fts5_query(search)
        if not search:
            return {"conversations": [], "total": 0}
        where.append(
            "c.id IN (SELECT DISTINCT m.conversation_id FROM messages m "
            "JOIN messages_fts fts ON fts.rowid = m.rowid WHERE fts.content MATCH ?)"
        )
        params.append(search)

    where_sql = " AND ".join(where)

    list_sql = f"""
        SELECT
            c.id, c.user_email, c.title, c.persona, c.created_at, c.updated_at,
            c.summary, c.summary_through_index, c.pinned, c.pinned_at,
            c.project_id,
            (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id) AS message_count,
            (SELECT content FROM messages
                WHERE conversation_id = c.id AND role = 'user'
                ORDER BY index_in_conversation ASC LIMIT 1) AS preview
        FROM conversations c
        WHERE {where_sql}
        ORDER BY c.pinned DESC, c.updated_at DESC
        LIMIT ? OFFSET ?
    """
    list_params = list(params) + [limit, offset]

    cursor = await db.execute(list_sql, list_params)
    rows = await cursor.fetchall()

    count_sql = f"SELECT COUNT(*) AS total FROM conversations c WHERE {where_sql}"
    cursor = await db.execute(count_sql, params)
    count_row = await cursor.fetchone()
    total = count_row["total"] if count_row else 0

    conversations = []
    for row in rows:
        conv = dict(row)
        conv["pinned"] = bool(conv.get("pinned"))
        preview = conv.get("preview")
        if preview and len(preview) > 120:
            conv["preview"] = preview[:117] + "..."
        conversations.append(conv)

    return {"conversations": conversations, "total": total}


async def search_user_messages(
    user_email: str,
    query: str,
    limit: int = 5,
    persona: Optional[str] = None,
    exclude_conversation_id: Optional[str] = None,
) -> dict:
    """
    Full-text search over a user's own past messages. Reuses the FTS5
    virtual table built for /api/chats search, but returns per-message
    rows with snippets and conversation metadata so an MCP tool can
    surface them to the model. Pinned conversations are boosted to the
    top of the result set; within a pin tier, ranking is FTS5 BM25
    (lower = more relevant).

    ``query`` goes through ``fts5_query``: plain words (all must match),
    "quoted phrases", OR between words and a trailing * prefix work.
    """
    query = fts5_query(query)
    if not query:
        return {"results": [], "total_matches": 0}

    db = await get_db()

    where = ["c.user_email = ?", "fts.content MATCH ?"]
    params: list[Any] = [user_email, query]
    if persona:
        where.append("c.persona = ?")
        params.append(persona)
    if exclude_conversation_id:
        where.append("c.id != ?")
        params.append(exclude_conversation_id)
    where_sql = " AND ".join(where)

    list_sql = f"""
        SELECT
            m.id AS message_id,
            m.role AS matching_message_role,
            m.created_at AS message_created_at,
            m.index_in_conversation AS message_index,
            c.id AS conversation_id,
            c.title AS conversation_title,
            c.persona AS persona,
            c.created_at AS conversation_created_at,
            c.pinned AS pinned,
            snippet(messages_fts, 0, '<<', '>>', '...', 16) AS snippet
        FROM messages_fts fts
        JOIN messages m ON m.rowid = fts.rowid
        JOIN conversations c ON c.id = m.conversation_id
        WHERE {where_sql}
        ORDER BY c.pinned DESC, bm25(messages_fts) ASC
        LIMIT ?
    """
    cursor = await db.execute(list_sql, list(params) + [limit])
    rows = await cursor.fetchall()

    count_sql = f"""
        SELECT COUNT(*) AS total
        FROM messages_fts fts
        JOIN messages m ON m.rowid = fts.rowid
        JOIN conversations c ON c.id = m.conversation_id
        WHERE {where_sql}
    """
    cursor = await db.execute(count_sql, params)
    count_row = await cursor.fetchone()
    total = int(count_row["total"]) if count_row else 0

    results = []
    for row in rows:
        results.append({
            "conversation_id": row["conversation_id"],
            "conversation_title": row["conversation_title"],
            "persona": row["persona"],
            "created_at": row["conversation_created_at"],
            "matching_message_role": row["matching_message_role"],
            "matching_message_index": row["message_index"],
            "matching_message_created_at": row["message_created_at"],
            "pinned": bool(row["pinned"]),
            "snippet": row["snippet"],
        })

    return {"results": results, "total_matches": total}


async def set_conversation_pinned(
    conversation_id: str,
    user_email: str,
    pinned: bool,
) -> Optional[dict]:
    """
    Pin or unpin a conversation. Returns the updated meta row (with
    ``pinned`` and ``pinned_at`` fields), or None if the conversation is
    not owned by the user. Idempotent.
    """
    async with write_txn() as db:
        pinned_at = _iso_now() if pinned else None
        cursor = await db.execute(
            "UPDATE conversations SET pinned = ?, pinned_at = ? "
            "WHERE id = ? AND user_email = ?",
            (1 if pinned else 0, pinned_at, conversation_id, user_email),
        )
        if cursor.rowcount == 0:
            return None
        meta = await _get_conversation_meta(conversation_id, user_email)
        if meta is not None and "pinned" in meta:
            meta["pinned"] = bool(meta["pinned"])
        return meta


async def get_conversation(conversation_id: str, user_email: str) -> Optional[dict]:
    """Load a conversation with all of its messages. Enforces user ownership."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT * FROM conversations WHERE id = ? AND user_email = ?",
        (conversation_id, user_email),
    )
    row = await cursor.fetchone()
    if row is None:
        return None

    conversation = dict(row)
    if "pinned" in conversation:
        conversation["pinned"] = bool(conversation["pinned"])
    # §28 follow-up: deserialize default_tags from its JSON column.
    # Malformed JSON (shouldn't happen — we wrote it) → treated as
    # unset rather than crashing.
    raw = conversation.get("default_tags")
    if raw:
        try:
            conversation["default_tags"] = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            conversation["default_tags"] = None
    else:
        conversation["default_tags"] = None

    cursor = await db.execute(
        """
        SELECT id, role, content, thinking, tool_calls, rag_context,
               attachments, created_at, token_count, index_in_conversation,
               persona
        FROM messages
        WHERE conversation_id = ?
        ORDER BY index_in_conversation ASC
        """,
        (conversation_id,),
    )
    msg_rows = await cursor.fetchall()
    conversation["messages"] = [_message_row_to_dict(r) for r in msg_rows]
    return conversation


async def update_conversation(
    conversation_id: str,
    user_email: str,
    title: Optional[str] = None,
    persona: Optional[str] = None,
) -> Optional[dict]:
    """Patch an existing conversation row. Pass any subset of
    ``title`` / ``persona``. Empty-set call is a no-op fast path
    that just returns the current row.

    ``persona`` is the conversation's pinned persona (set by the
    Chat/Code/Research selector). Patching it here persists the user's
    selection; the A3 per-turn router then composes each turn from that
    pin plus the routed profile."""
    async with write_txn() as db:
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if persona is not None:
            updates.append("persona = ?")
            params.append(persona)
        if not updates:
            return await _get_conversation_meta(conversation_id, user_email)

        updates.append("updated_at = ?")
        params.append(_iso_now())
        params.extend([conversation_id, user_email])

        cursor = await db.execute(
            f"UPDATE conversations SET {', '.join(updates)} "
            f"WHERE id = ? AND user_email = ?",
            params,
        )
        if cursor.rowcount == 0:
            return None
        return await _get_conversation_meta(conversation_id, user_email)


async def _get_conversation_meta(
    conversation_id: str, user_email: str
) -> Optional[dict]:
    db = await get_db()
    cursor = await db.execute(
        "SELECT * FROM conversations WHERE id = ? AND user_email = ?",
        (conversation_id, user_email),
    )
    meta = _row_to_dict(await cursor.fetchone())
    if meta is not None and "pinned" in meta:
        meta["pinned"] = bool(meta["pinned"])
    return meta


async def delete_conversation(conversation_id: str, user_email: str) -> bool:
    async with write_txn() as db:
        cursor = await db.execute(
            "SELECT id FROM conversations WHERE id = ? AND user_email = ?",
            (conversation_id, user_email),
        )
        if await cursor.fetchone() is None:
            return False

        # Explicit delete for the FTS trigger and ordering guarantees — we don't
        # rely on ON DELETE CASCADE since SQLite's FK cascades don't fire the
        # per-row delete triggers on the child table consistently across versions.
        await db.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
        await db.execute("DELETE FROM conversation_sources WHERE conversation_id = ?", (conversation_id,))
        await db.execute("DELETE FROM pending_actions WHERE conversation_id = ?", (conversation_id,))
        await db.execute("UPDATE shared_text SET kind = 'user', id = user_email WHERE kind = 'chat' AND id = ? "
                         "AND NOT EXISTS (SELECT 1 FROM shared_text s WHERE s.kind = 'user' "
                         "AND s.id = shared_text.user_email)", (conversation_id,))
        await db.execute("DELETE FROM shared_text WHERE kind IN ('chat', 'own_only') AND id = ?",
                         (conversation_id,))
        # Memory proposals extracted from this conversation. `proposed_memories` has
        # a plain conversation_id with NO foreign key, so unlike `artifacts` and
        # `conversation_plans` nothing cleans it up implicitly. Left behind, the rows
        # are not merely dead weight: list_pending() is USER-scoped, so proposals
        # from a deleted conversation keep rendering as accept/reject pills and keep
        # occupying the MAX_PENDING=10 budget. Measured 2026-09-02 before this fix,
        # one user sat at 10/10 pending with every slot belonging to a conversation
        # they had deleted.
        await db.execute(
            "DELETE FROM proposed_memories WHERE conversation_id = ? AND user_email = ?",
            (conversation_id, user_email),
        )
        await db.execute(
            "DELETE FROM conversations WHERE id = ? AND user_email = ?",
            (conversation_id, user_email),
        )
        return True


async def count_conversations(user_email: str) -> int:
    db = await get_db()
    cursor = await db.execute(
        "SELECT COUNT(*) AS total FROM conversations WHERE user_email = ?",
        (user_email,),
    )
    row = await cursor.fetchone()
    return int(row["total"]) if row else 0


# ==============================================================================
# Messages
# ==============================================================================

async def add_message(
    conversation_id: str,
    role: str,
    content: str,
    thinking: Optional[str] = None,
    tool_calls: Optional[list] = None,
    rag_context: Optional[dict] = None,
    attachments: Optional[list] = None,
    token_count: Optional[int] = None,
    persona: Optional[str] = None,
) -> dict:
    async with write_txn() as db:
        msg_id = str(uuid.uuid4())
        now = _iso_now()

        cursor = await db.execute(
            "SELECT COALESCE(MAX(index_in_conversation), -1) + 1 AS next_idx "
            "FROM messages WHERE conversation_id = ?",
            (conversation_id,),
        )
        row = await cursor.fetchone()
        next_index = int(row["next_idx"]) if row else 0

        await db.execute(
            """
            INSERT INTO messages
                (id, conversation_id, index_in_conversation, role, content,
                 thinking, tool_calls, rag_context, attachments, created_at,
                 token_count, persona)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                msg_id,
                conversation_id,
                next_index,
                role,
                content,
                thinking,
                json.dumps(tool_calls) if tool_calls is not None else None,
                json.dumps(rag_context) if rag_context is not None else None,
                json.dumps(attachments) if attachments is not None else None,
                now,
                token_count,
                persona,
            ),
        )
        await db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )

        return {
            "id": msg_id,
            "conversation_id": conversation_id,
            "index_in_conversation": next_index,
            "role": role,
            "content": content,
            "thinking": thinking,
            "tool_calls": tool_calls,
            "rag_context": rag_context,
            "attachments": attachments,
            "created_at": now,
            "token_count": token_count,
            "persona": persona,
        }


async def delete_messages_from(conversation_id: str, message_id: str) -> Optional[int]:
    """Delete a user message and every message after it, for Retry and Edit.

    The turn that follows re-sends that message (Retry) or a new text in its
    place (Edit), so the model sees the conversation as it was before it. The
    caller has already checked the conversation belongs to the user.

    Returns how many messages went, or None when ``message_id`` is not a user
    message of this conversation (nothing is deleted then). A user row with
    tool_calls is one too: the server wrote it (action_store.py). Actions the
    deleted answers proposed go with them. A summary that
    covers any deleted message is cleared, so the next compaction rebuilds it
    from what is left. The FTS index follows through messages_fts_delete.
    """
    async with write_txn() as db:
        cursor = await db.execute(
            "SELECT index_in_conversation, role, tool_calls FROM messages "
            "WHERE id = ? AND conversation_id = ?",
            (message_id, conversation_id),
        )
        row = await cursor.fetchone()
        if row is None or row["role"] != "user" or row["tool_calls"] is not None:
            return None
        from_index = int(row["index_in_conversation"])

        await db.execute(
            "DELETE FROM pending_actions WHERE conversation_id = ? AND message_id IN "
            "(SELECT id FROM messages WHERE conversation_id = ? AND index_in_conversation >= ?)",
            (conversation_id, conversation_id, from_index),
        )

        cursor = await db.execute(
            "DELETE FROM messages WHERE conversation_id = ? AND index_in_conversation >= ?",
            (conversation_id, from_index),
        )
        deleted = cursor.rowcount
        await db.execute(
            "UPDATE conversations SET summary = NULL, summary_through_index = NULL "
            "WHERE id = ? AND summary_through_index IS NOT NULL AND summary_through_index >= ?",
            (conversation_id, from_index),
        )
        await db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (_iso_now(), conversation_id),
        )
        return deleted


async def get_messages_after_index(conversation_id: str, index: int) -> list[dict]:
    db = await get_db()
    cursor = await db.execute(
        """
        SELECT id, role, content, thinking, tool_calls, rag_context,
               attachments, created_at, token_count, index_in_conversation,
               persona
        FROM messages
        WHERE conversation_id = ? AND index_in_conversation > ?
        ORDER BY index_in_conversation ASC
        """,
        (conversation_id, index),
    )
    rows = await cursor.fetchall()
    return [_message_row_to_dict(r) for r in rows]


async def update_summary(
    conversation_id: str, summary: str, through_index: int
) -> None:
    async with write_txn() as db:
        await db.execute(
            "UPDATE conversations SET summary = ?, summary_through_index = ?, updated_at = ? "
            "WHERE id = ?",
            (summary, through_index, _iso_now(), conversation_id),
        )
