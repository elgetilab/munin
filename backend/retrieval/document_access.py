"""Who may do what with an uploaded document (ADR 0014).

This is the only module that builds the path of a user's document or of its
parsed text, or queries the user_docs collection; tests/test_document_access.py
enforces it. Everybody
else asks here, with the account key of the caller (user_key.py).

A document with a row in the ``documents`` table is judged by that row. One
without is judged as before the table existed: it belongs to the key whose
folder holds it or whose key is on its index points. That second rule stays for
good, so nothing depends on ``backfill`` being finished, and files added by an
older version or by an operator keep working.

May be given to a language model is a right of its own. It equals "may read"
unless an extension registered a check, which can only withhold.

If chats.db cannot be read the functions here raise. A guess could show a
deleted document.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Optional

import chat_store
import docparse
import extension_loader
from database import DOC_ENCODER, DOC_ENCODERS, DOC_QUERY_PREFIX, get_qdrant
from extension_loader import Document

logger = logging.getLogger(__name__)

USER_DOCS_DIR = os.getenv("USER_DOCS_DIR", "/data/user_docs")
OCR_CACHE_DIR = os.getenv(
    "USER_DOCS_OCR_CACHE_DIR",
    os.path.join(os.path.dirname(USER_DOCS_DIR.rstrip("/")) or "/data", "ocr_cache"),
)
# The text of the documents as docparse read it. Beside the folders of the documents,
# because each of those holds exactly one file.
PARSED_DIR = os.getenv(
    "USER_DOCS_PARSED_DIR",
    os.path.join(os.path.dirname(USER_DOCS_DIR.rstrip("/")) or "/data", "user_docs_parsed"),
)
USER_DOCS_COLLECTION = "user_docs"
# What the index was built with, kept on the collection itself. A collection from
# before that has none and was built with FIRST_ENCODER.
INDEX = {"encoder": DOC_ENCODER, "query_prefix": DOC_QUERY_PREFIX, "schema": 1}
FIRST_ENCODER = {"encoder": "bge-base", "query_prefix": "", "schema": 1}

# All document checks of one question together. They run while the user waits.
CHECK_LIMIT_S = 3.0
BACKFILL_BATCH = 200
# For a document whose own time is unknown. Fixed, so two hosts write equal rows.
NO_TIME = "1970-01-01T00:00:00Z"

WITHHELD = (
    "This document is withheld: this installation does not allow its content to be given "
    "to a language model right now. It is still stored for the user. Tell the user that it "
    "is withheld. Do not guess what it contains and do not say that it does not exist."
)


class Withheld(Exception):
    """The user has this document, but a language model may not get it."""

    def __init__(self, doc_id: str, filename: str) -> None:
        super().__init__(f"document {doc_id} is withheld from the model")
        self.doc_id = doc_id
        self.filename = filename

    def as_result(self) -> dict:
        """What a tool returns instead of the content."""
        return {"error": WITHHELD, "withheld": True,
                "document_id": self.doc_id, "filename": self.filename}


@dataclass(frozen=True)
class ForModel:
    """``status``: "ok", "missing" or "withheld". ``path`` is set only for "ok",
    and may be None there too: a document can have index points and no file."""
    status: str
    filename: str = ""
    path: Optional[str] = None


def caller() -> Optional[str]:
    """The account key of the running tool call."""
    from mcp.context import current_user_email
    return current_user_email.get()


# ==============================================================================
# Keys, folders and the OCR copies
# ==============================================================================

def _norm(user: str) -> str:
    return user.strip().lower()


def user_hash(user: str) -> str:
    """The name of a user's folder."""
    return hashlib.sha256(_norm(user).encode("utf-8")).hexdigest()[:16]


# Document ids reach here from URLs and chat content blocks, and name a
# directory that is removed on delete, so only the shape new_document mints is
# ever joined into a path: "..", "." or "../<hash>/<id>" once reached every
# user's tree (DELETE /api/documents/%2e%2e) or another user's files.
_DOC_ID_RE = re.compile(r"doc_[0-9a-f]{12}")


def _valid_id(doc_id: Any) -> bool:
    return isinstance(doc_id, str) and bool(_DOC_ID_RE.fullmatch(doc_id))


def _user_dir(user: str) -> str:
    return os.path.join(USER_DOCS_DIR, user_hash(user))


def _doc_dir(user: str, doc_id: str) -> str:
    if not _valid_id(doc_id):
        raise ValueError(f"invalid document id: {doc_id!r}")
    return os.path.join(_user_dir(user), doc_id)


def _first_file(folder: str) -> Optional[str]:
    """An upload is exactly one file in its own folder."""
    try:
        for name in sorted(os.listdir(folder)):
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                return full
    except OSError:
        pass
    return None


def _stored_file(user: str, doc_id: Any) -> Optional[str]:
    return _first_file(_doc_dir(user, doc_id)) if user and _valid_id(doc_id) else None


def _iso(timestamp: Optional[float] = None) -> str:
    at = (datetime.now(timezone.utc) if timestamp is None
          else datetime.fromtimestamp(timestamp, tz=timezone.utc))
    return at.isoformat().replace("+00:00", "Z")


def scan_folder(user: str) -> dict[str, dict]:
    """``{document id: {filename, upload_time}}`` of the user's folder, for files
    that are not in the index. Ask ``drop_unreadable`` before showing them."""
    out: dict[str, dict] = {}
    user_dir = _user_dir(user)
    if not os.path.isdir(user_dir):
        return out
    for doc_id in os.listdir(user_dir):
        doc_path = os.path.join(user_dir, doc_id)
        if not os.path.isdir(doc_path):
            continue
        try:
            entries = os.listdir(doc_path)
        except OSError:
            continue
        if not entries:
            continue
        try:
            upload_time = _iso(os.path.getmtime(os.path.join(doc_path, entries[0])))
        except OSError:
            upload_time = _iso()
        out[doc_id] = {"filename": entries[0], "upload_time": upload_time}
    return out


def ocr_cache_path(file_bytes: bytes) -> str:
    """Where the OCR output for these bytes lives. Content-addressed, so the same
    bytes uploaded twice OCR once. The only place that derives the name:
    writing and evicting have to agree on it."""
    digest = hashlib.sha256(file_bytes).hexdigest()[:16]
    return os.path.join(OCR_CACHE_DIR, f"{digest}_ocr.pdf")


def evict_ocr_cache(file_bytes: bytes) -> bool:
    """Drop the OCR'd copy of a document that is being deleted. True if one went.

    The copy holds the full content as searchable text, so leaving it means a
    readable copy of a deleted document stays on the server. If two users
    uploaded identical bytes this evicts the entry of both. That is fine: it is
    derived data, and the surviving document is already embedded.
    """
    path = ocr_cache_path(file_bytes)
    try:
        if os.path.isfile(path):
            os.unlink(path)
            logger.info("evicted OCR cache entry %s", os.path.basename(path))
            return True
    except OSError as e:
        logger.warning("could not evict OCR cache entry %s: %s", path, e)
    return False


# ==============================================================================
# The parsed text of a document. The functions here block: call them in a thread.
# ==============================================================================

def _parsed_file(folder_hash: str, doc_id: str) -> str:
    return os.path.join(PARSED_DIR, folder_hash, f"{doc_id}.parsed")


def _parsed_of(path: str) -> str:
    """For the stored file of a document, as for_model, model_path and file_path hand
    it out: they decided who may have it, so there is nothing to decide here."""
    folder, name = os.path.split(os.path.abspath(path))
    parent, doc_id = os.path.split(folder)
    root, folder_hash = os.path.split(parent)
    if not name or not _valid_id(doc_id) or root != os.path.abspath(USER_DOCS_DIR):
        raise ValueError("not the file of a stored document")
    return _parsed_file(folder_hash, doc_id)


def load_parsed(path: str) -> Optional[docparse.Parsed]:
    """What save_parsed stored for this document. None: nothing that can be used."""
    try:
        with open(_parsed_of(path), "rb") as f:
            return docparse.load(f.read())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        logger.warning("stored text of a document is not usable: %s", type(e).__name__)
        return None


def save_parsed(path: str, parsed: docparse.Parsed) -> None:
    """Keep the text beside the document, as long as the document exists."""
    target = _parsed_of(path)
    folder = os.path.dirname(target)
    os.makedirs(PARSED_DIR, mode=0o700, exist_ok=True)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    handle, draft = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(parsed.dump())
        os.replace(draft, target)
    except BaseException:
        os.unlink(draft)
        raise
    # After writing: a deletion removes the document before its text, so either it
    # finds this file or this finds the document gone.
    if not os.path.isfile(path):
        _remove_parsed(target)


def _remove_parsed(target: str) -> bool:
    try:
        os.unlink(target)
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("could not remove %s: %s", os.path.basename(target), e)
        return False
    return True


def parsed_headers(user: str) -> dict[str, dict]:
    """``{document id: header}`` for the user's list, without reading the texts."""
    out: dict[str, dict] = {}
    folder = os.path.join(PARSED_DIR, user_hash(user))
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        doc_id, ext = os.path.splitext(name)
        if ext == ".parsed" and _valid_id(doc_id):
            try:
                with open(os.path.join(folder, name), "rb") as f:
                    out[doc_id] = docparse.load_header(f.readline(1 << 16))
            except (OSError, ValueError):
                continue
    return out


def _sweep_parsed() -> int:
    """Remove texts whose document is gone: a removal failed, or converge_emails.py
    moved the folder. Drafts of a stopped process too. Returns how many."""
    removed = 0
    if not os.path.isdir(PARSED_DIR):
        return 0
    for folder_hash in os.listdir(PARSED_DIR):
        folder = os.path.join(PARSED_DIR, folder_hash)
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            doc_id, ext = os.path.splitext(name)
            full = os.path.join(folder, name)
            try:
                old = ext == ".tmp" and time.time() - os.path.getmtime(full) > 3600
            except OSError:
                continue
            if old or ext == ".parsed" and _first_file(os.path.join(USER_DOCS_DIR, folder_hash, doc_id)) is None:
                removed += _remove_parsed(full)
    return removed


# ==============================================================================
# The index. The functions here block: call them in a thread.
# ==============================================================================

class WrongIndex(RuntimeError):
    """The index was built with something else than what is configured. Vectors of
    two encoders do not compare, and equal widths would hide it."""


def ensure_collection() -> bool:
    """
    Create the `user_docs` Qdrant collection if it doesn't already exist, and
    add payload indexes for user_email / conversation_id so filtered searches
    are fast. Safe to call repeatedly. Raises WrongIndex.
    """
    qdrant = get_qdrant()
    if qdrant is None:
        logger.warning("Qdrant not available, skipping user_docs collection setup")
        return False

    try:
        from qdrant_client.http import models as qm

        existing = {c.name for c in qdrant.get_collections().collections}
        if USER_DOCS_COLLECTION not in existing:
            qdrant.create_collection(
                collection_name=USER_DOCS_COLLECTION,
                vectors_config=qm.VectorParams(
                    size=DOC_ENCODERS[DOC_ENCODER]["dim"], distance=qm.Distance.COSINE
                ),
                metadata=INDEX,
            )
            logger.info("Created Qdrant collection: %s", USER_DOCS_COLLECTION)
        else:
            found = qdrant.get_collection(USER_DOCS_COLLECTION).config.metadata or {}
            built_with = {k: found.get(k, FIRST_ENCODER[k]) for k in INDEX}
            if built_with != INDEX:
                raise WrongIndex(f"The index {USER_DOCS_COLLECTION} was built with {built_with}, but "
                                 f"{INDEX} is configured. Set DOC_ENCODER back, or build a new index.")
            if built_with.items() - found.items():
                qdrant.update_collection(USER_DOCS_COLLECTION, metadata=INDEX)

        for field_name in ("user_email", "conversation_id", "document_id"):
            try:
                qdrant.create_payload_index(
                    collection_name=USER_DOCS_COLLECTION,
                    field_name=field_name,
                    field_schema=qm.PayloadSchemaType.KEYWORD,
                )
            except Exception:
                # Index likely already exists; ignore.
                pass

        return True
    except WrongIndex:
        raise
    except Exception:
        logger.exception("Failed to set up user_docs collection")
        return False


def search_filter(user: str, *, conversation_id: Optional[str] = None,
                  project_id: Optional[str] = None, document_id: Optional[str] = None):
    """The only filter for a user's points. It always names the user."""
    from qdrant_client.http import models as qm
    wanted = {"user_email": user, "conversation_id": conversation_id,
              "project_id": project_id, "document_id": document_id}
    return qm.Filter(must=[qm.FieldCondition(key=k, match=qm.MatchValue(value=v))
                           for k, v in wanted.items() if k == "user_email" or v])


def query_points(vector: list, where: Any, limit: int) -> list:
    return get_qdrant().query_points(
        collection_name=USER_DOCS_COLLECTION, query=vector, query_filter=where,
        limit=limit, with_payload=True).points


def scroll_points(where: Any = None, fields: Any = True, page: int = 256) -> Iterator[dict]:
    """The payloads of all points that match."""
    qdrant, offset = get_qdrant(), None
    while True:
        points, offset = qdrant.scroll(
            collection_name=USER_DOCS_COLLECTION, scroll_filter=where, limit=page,
            offset=offset, with_payload=fields, with_vectors=False)
        for p in points:
            yield p.payload or {}
        if offset is None:
            return


def count_points(user: str, doc_id: str) -> int:
    """How many chunks of this document are in the index. 0 means unsearchable."""
    qdrant = get_qdrant()
    if qdrant is None or not doc_id:
        return 0
    try:
        res = qdrant.count(collection_name=USER_DOCS_COLLECTION, exact=True,
                           count_filter=search_filter(user, document_id=doc_id))
        return int(getattr(res, "count", 0))
    except Exception:
        logger.warning("counting the points of %s failed", doc_id)
        return 0


class IndexFailed(Exception):
    """The index gave no answer, which is not the same as "no such point"."""


def _one_point(user: str, doc_id: str) -> Optional[dict]:
    """The payload of one point of this user's document, without its text. None:
    there is none. Raises IndexFailed when that could not be found out."""
    qdrant = get_qdrant()
    if qdrant is None:
        raise IndexFailed("no index")
    try:
        points, _ = qdrant.scroll(
            collection_name=USER_DOCS_COLLECTION, limit=1, with_vectors=False,
            scroll_filter=search_filter(user, document_id=doc_id),
            with_payload=["filename", "conversation_id", "project_id"])
        return (points[0].payload or {}) if points else None
    except Exception as e:
        logger.warning("looking up %s in the index failed: %s", doc_id, e)
        raise IndexFailed(str(e)) from e


def _delete_points(user: str, doc_id: str) -> None:
    from qdrant_client.http import models as qm
    get_qdrant().delete(collection_name=USER_DOCS_COLLECTION,
                        points_selector=qm.FilterSelector(
                            filter=search_filter(user, document_id=doc_id)))


# ==============================================================================
# May read, may manage
# ==============================================================================

async def _rows(ids: Iterable[Any]) -> dict[str, dict]:
    wanted = list({i for i in ids if isinstance(i, str)})
    out: dict[str, dict] = {}
    if not wanted:
        return out
    db = await chat_store.get_db()
    for start in range(0, len(wanted), 500):     # SQLite limits the parameters of a statement
        part = wanted[start:start + 500]
        cur = await db.execute(
            f"SELECT * FROM documents WHERE id IN ({','.join('?' * len(part))})", part)
        out.update({r["id"]: dict(r) for r in await cur.fetchall()})
    return out


def _owns(row: dict, user: str) -> bool:
    """The rule for a document with a record."""
    return row["deleted_at"] is None and _norm(row["user_email"]) == _norm(user)


async def _readable(user: Optional[str], ids: Iterable[Any]) -> dict[str, dict]:
    """Those of ``ids`` the user may read, with what is known about them."""
    if not user:
        return {}
    ids = list({i for i in ids if isinstance(i, str) and i})
    rows = await _rows(ids)
    out: dict[str, dict] = {}
    for doc_id in ids:
        if doc_id in rows:
            if _owns(rows[doc_id], user):
                out[doc_id] = rows[doc_id]
            continue
        path = _stored_file(user, doc_id)
        # A check gets the chat and the project, which only the index knows here.
        point, unsure = None, False
        if path is None or checks_registered():
            try:
                point = await asyncio.to_thread(_one_point, user, doc_id)
            except IndexFailed:
                unsure = True
        if path or point is not None:
            point = point or {}
            out[doc_id] = {"filename": os.path.basename(path) if path else point.get("filename"),
                           "conversation_id": point.get("conversation_id"),
                           "project_id": point.get("project_id"), "unsure": unsure}
    return out


async def may_read(user: Optional[str], doc_id: Any) -> bool:
    return bool(await _readable(user, [doc_id]))


async def may_manage(user: Optional[str], doc_id: Any) -> bool:
    """Delete, and later share. The owner's right, like reading, until sharing exists."""
    return await may_read(user, doc_id)


async def drop_unreadable(user: str, ids: Iterable[Any]) -> list:
    """Of ids that this user's index filter or folder gave, those still readable:
    the index and the disk can lag behind a deletion."""
    ids = list(ids)
    rows = await _rows(ids)
    return [i for i in ids if i not in rows or _owns(rows[i], user)]


async def file_path(user: Optional[str], doc_id: Any) -> Optional[str]:
    """The stored file, for the user and for indexing. Not for a model."""
    return _stored_file(user, doc_id) if await may_read(user, doc_id) else None


# ==============================================================================
# May be given to the model
# ==============================================================================

def checks_registered() -> bool:
    """False on an install without a document check. Callers use it to leave out
    work that only a check makes necessary."""
    return bool(extension_loader.document_checks)


_unfinished: set = set()     # asyncio keeps only weak references to tasks


async def _allowed(user: str, documents: list[Document]) -> set[str]:
    """The ids every registered check says a clear yes to."""
    checks = list(extension_loader.document_checks)
    ids = [d.id for d in documents]
    if not checks or not ids:
        return set(ids)
    started = time.monotonic()
    tasks = [asyncio.create_task(check(user, list(documents))) for check in checks]
    try:
        # Not wait_for: that waits on for a check that ignores its cancellation.
        await asyncio.wait(tasks, timeout=CHECK_LIMIT_S)
        late = time.monotonic() - started > CHECK_LIMIT_S
        allowed = set(ids)
        for check, task in zip(checks, tasks):
            name = getattr(check, "__qualname__", "?")
            if late or not task.done():
                # A check that blocked the loop cannot be stopped, but it does not count.
                why = f"took longer than {CHECK_LIMIT_S:g} s"
            elif task.cancelled():
                why = "was cancelled"
            elif task.exception() is not None:
                why = f"failed with {type(task.exception()).__name__}"
            elif not isinstance(task.result(), dict):
                why = f"returned {type(task.result()).__name__} instead of a dict"
            else:
                answer = task.result()
                unclear = [i for i in ids if not isinstance(answer.get(i), bool)]
                if unclear:
                    logger.warning("document check %s gave no clear answer for %s: withheld",
                                   name, unclear)
                allowed &= {i for i in ids if answer.get(i) is True}
                continue
            logger.warning("document check %s %s: withheld %s", name, why, ids)
            allowed.clear()
        return allowed
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
                _unfinished.add(task)
                task.add_done_callback(_forget)


def _forget(task: asyncio.Task) -> None:
    _unfinished.discard(task)
    if not task.cancelled():
        task.exception()     # read it, or asyncio logs it as never retrieved


async def for_model(user: Optional[str], ids: Iterable[Any]) -> dict[Any, ForModel]:
    """For each id, whether a language model may get it, and the file if so.
    One question to the checks, however many documents."""
    ids = list(dict.fromkeys(i for i in ids if isinstance(i, str)))
    known = await _readable(user, ids)
    out = {i: ForModel("missing") for i in ids}
    paths: dict[str, Optional[str]] = {}
    for doc_id, info in known.items():
        path = _stored_file(user, doc_id)
        if not path and "id" in info:
            # A record alone is not content: an older version deleted it, say.
            try:
                if await asyncio.to_thread(_one_point, user, doc_id) is None:
                    continue
            except IndexFailed:
                continue
        paths[doc_id] = path
    allowed = await _allowed(user or "", [
        Document(id=i, filename=known[i]["filename"] or "", owner_id=user or "",
                 conversation_id=known[i]["conversation_id"], project_id=known[i]["project_id"])
        # Asked without its chat and project, a check that goes by them could say yes.
        for i in paths if not known[i].get("unsure")])
    for doc_id, path in paths.items():
        name = known[doc_id]["filename"] or doc_id
        out[doc_id] = (ForModel("ok", name, path) if doc_id in allowed
                       else ForModel("withheld", name))
    return out


async def model_status(user: Optional[str], ids: Iterable[Any]) -> dict[Any, str]:
    return {i: d.status for i, d in (await for_model(user, ids)).items()}


async def model_path(user: Optional[str], doc_id: Any) -> Optional[str]:
    """The stored file, to be shown to a model. None: there is none. Raises
    Withheld, so a caller that forgets the case fails instead of leaking."""
    doc = (await for_model(user, [doc_id])).get(doc_id) if isinstance(doc_id, str) else None
    if doc is None:
        return None
    if doc.status == "withheld":
        raise Withheld(doc_id, doc.filename)
    return doc.path


# ==============================================================================
# Add and delete
# ==============================================================================

async def new_document(user: str, filename: str, conversation_id: Optional[str] = None,
                       project_id: Optional[str] = None) -> tuple[str, str]:
    """Record a new document. Returns its id and the path to write the file to.
    The record comes first: without it nothing is stored."""
    doc_id = f"doc_{uuid.uuid4().hex[:12]}"
    folder = _doc_dir(user, doc_id)
    name = os.path.basename(filename)
    now = _iso()
    async with chat_store.write_txn() as db:
        await db.execute(
            "INSERT INTO documents (id, user_email, filename, conversation_id, project_id, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (doc_id, _norm(user), name, conversation_id or None, project_id or None, now, now))
    os.makedirs(folder, exist_ok=True)
    return doc_id, os.path.join(folder, name)


async def add_points(user: str, doc_id: str, points: list) -> int:
    """Put a document's chunks into the index. 0 if it was deleted meanwhile."""
    def write() -> None:
        ensure_collection()
        get_qdrant().upsert(collection_name=USER_DOCS_COLLECTION, points=points)

    await asyncio.to_thread(write)
    # After writing: a deletion marks the record before it removes the points,
    # so either it sees these points or this sees the mark.
    if not await drop_unreadable(user, [doc_id]):
        await asyncio.to_thread(_delete_points, user, doc_id)
        return 0
    return len(points)


def _remove_content(user: str, doc_id: str) -> bool:
    """Remove the OCR copy, the folder, the parsed text and the points. False if
    something failed; the next start tries again."""
    ok = True
    folder = _doc_dir(user, doc_id)
    if os.path.isdir(folder):
        try:
            # First: the name of the OCR copy is derived from the file's bytes.
            for entry in os.listdir(folder):
                if entry.lower().endswith(".pdf"):
                    with open(os.path.join(folder, entry), "rb") as f:
                        evict_ocr_cache(f.read())
        except OSError as e:
            logger.warning("OCR cache eviction skipped for %s: %s", doc_id, e)
        try:
            shutil.rmtree(folder)
        except OSError as e:
            ok = False
            logger.warning("Failed to delete the folder of %s: %s", doc_id, e)
    # After the folder, see save_parsed.
    ok = _remove_parsed(_parsed_file(user_hash(user), doc_id)) and ok
    if get_qdrant() is None:
        return False
    try:
        _delete_points(user, doc_id)
    except Exception as e:
        ok = False
        logger.warning("Failed to delete points for %s: %s", doc_id, e)
    return ok


def _held_by_others(user: str, doc_id: str) -> bool:
    """Whether another user's folder or points carry the same id. Only data moved
    by hand can look like that."""
    mine = user_hash(user)
    try:
        if any(h != mine and os.path.isdir(os.path.join(USER_DOCS_DIR, h, doc_id))
               for h in os.listdir(USER_DOCS_DIR)):
            return True
    except OSError:
        pass
    qdrant = get_qdrant()
    if qdrant is None:
        return False
    from qdrant_client.http import models as qm

    def field(key: str, value: str):
        return qm.FieldCondition(key=key, match=qm.MatchValue(value=value))
    try:
        return bool(qdrant.scroll(
            collection_name=USER_DOCS_COLLECTION, limit=1, with_payload=False, with_vectors=False,
            scroll_filter=qm.Filter(must=[field("document_id", doc_id)],
                                    must_not=[field("user_email", user)]))[0])
    except Exception as e:
        logger.warning("looking up %s in the index failed: %s", doc_id, e)
        return False


async def delete(user: Optional[str], doc_id: Any) -> bool:
    """Delete a document. False if the user has no such document; a second
    delete of one's own succeeds and finishes what the first could not."""
    if not user or not _valid_id(doc_id):
        return False
    row = (await _rows([doc_id])).get(doc_id)
    if row is None or row["deleted_at"] is None:
        if not await may_manage(user, doc_id):
            return False
        # A mark for an id that two users hold would hide the other's file.
        if row is not None or not await asyncio.to_thread(_held_by_others, user, doc_id):
            now = _iso()
            async with chat_store.write_txn() as db:
                # An upsert: the backfill may have added the row since.
                await db.execute(
                    "INSERT INTO documents (id, user_email, filename, created_at, updated_at, deleted_at) "
                    "VALUES (?,?,'',?,?,?) ON CONFLICT(id) DO UPDATE SET filename = '', "
                    "conversation_id = NULL, project_id = NULL, updated_at = excluded.updated_at, "
                    "deleted_at = excluded.deleted_at "
                    "WHERE user_email = excluded.user_email AND deleted_at IS NULL",
                    (doc_id, _norm(user), now, now, now))
    elif _norm(row["user_email"]) != _norm(user):
        return False
    # From here on nobody sees it, whatever happens to the content.
    await asyncio.to_thread(_remove_content, user, doc_id)
    return True


async def unfile_project(user: str, project_id: str) -> None:
    """A project was deleted: its documents stay, filed nowhere."""
    async with chat_store.write_txn() as db:
        await db.execute(
            "UPDATE documents SET project_id = NULL, updated_at = ? "
            "WHERE project_id = ? AND user_email = ?", (_iso(), project_id, _norm(user)))

    def clear() -> None:
        from qdrant_client.http import models as qm
        qdrant = get_qdrant()
        if qdrant is not None:
            qdrant.delete_payload(
                collection_name=USER_DOCS_COLLECTION, keys=["project_id"],
                points=qm.FilterSelector(
                    filter=search_filter(user, project_id=project_id)))
    await asyncio.to_thread(clear)


# ==============================================================================
# Records for documents from before the table
# ==============================================================================

def _survey_points() -> dict[str, dict[str, dict]]:
    """``{document id: {user key as stored: payload}}``. Raises if the index
    cannot be read to its end."""
    out: dict[str, dict[str, dict]] = {}
    fields = ["document_id", "user_email", "filename", "conversation_id", "project_id", "upload_time"]
    for p in scroll_points(fields=fields, page=1000):
        if _valid_id(p.get("document_id")) and isinstance(p.get("user_email"), str):
            out.setdefault(p["document_id"], {}).setdefault(p["user_email"], p)
    return out


def _survey_folders() -> dict[str, dict[str, str]]:
    """``{document id: {user hash: stored file}}``, without following links."""
    out: dict[str, dict[str, str]] = {}
    if not os.path.isdir(USER_DOCS_DIR):
        return out
    with os.scandir(USER_DOCS_DIR) as users:
        for u in users:
            if not u.is_dir(follow_symlinks=False):
                continue
            with os.scandir(u.path) as docs:
                for d in docs:
                    if _valid_id(d.name) and d.is_dir(follow_symlinks=False):
                        path = _first_file(d.path)
                        if path:
                            out.setdefault(d.name, {})[u.name] = path
    return out


def _new_row(doc_id: str, key: str, path: Optional[str], point: Optional[dict]) -> tuple:
    """The parameters of the insert. Every value is the document's own, not the
    time of the backfill, so the same store gives the same rows on two hosts."""
    def text(name: str) -> Optional[str]:
        value = (point or {}).get(name)
        return value if isinstance(value, str) and value else None

    at = text("upload_time")
    if at is None and path:
        try:
            at = _iso(os.path.getmtime(path))
        except OSError:
            pass
    name = os.path.basename(path) if path else text("filename")
    return (doc_id, key, name or doc_id, text("conversation_id"), text("project_id"), key,
            at or NO_TIME, at or NO_TIME)


async def backfill() -> dict[str, int]:
    """Give every document without a record one, finish interrupted deletions and
    correct owners after a move of user keys. Safe to repeat and to interrupt.

    The owner comes from the folder and from the key on the index points. The
    server wrote both from the authenticated key. Attachments stored with
    messages, chat ids and file names are never a reason: a client sends those.
    """
    if get_qdrant() is None or not await asyncio.to_thread(ensure_collection):
        # Chat and project are known only to the index. A record made without
        # it would lose them.
        logger.warning("documents backfill: no index, will try at the next start")
        return {}
    points = await asyncio.to_thread(_survey_points)
    folders = await asyncio.to_thread(_survey_folders)
    if points and not folders:
        # Looks like a missing mount. Owners would be taken from the index alone.
        logger.warning("documents backfill: no user folders in %s, will try at the next start", USER_DOCS_DIR)
        return {}

    db = await chat_store.get_db()
    cur = await db.execute(" UNION ".join(
        f"SELECT user_email FROM {t}" for t in
        ("conversations", "projects", "artifacts", "user_profiles", "documents")))
    keys = {_norm(r[0]) for r in await cur.fetchall() if r[0]}
    keys |= {_norm(k) for by_key in points.values() for k in by_key}
    key_of = {user_hash(k): k for k in keys}
    rows = {r["id"]: dict(r) for r in await (await db.execute(
        "SELECT id, user_email, deleted_at FROM documents")).fetchall()}

    counts: Counter = Counter()
    new: list[tuple] = []
    moved: list[tuple] = []
    for doc_id in sorted(points.keys() | folders.keys()):
        by_key, by_hash = points.get(doc_id, {}), folders.get(doc_id, {})
        holders = {user_hash(k) for k in by_key} | set(by_hash)
        only = key_of.get(next(iter(holders))) if len(holders) == 1 else None
        row = rows.get(doc_id)
        if row is None:
            if len(holders) > 1:
                counts["held_by_several"] += 1
                logger.warning("documents backfill: %s is held by several users, no record", doc_id)
            elif only is None:
                counts["owner_unknown"] += 1
            else:
                new.append(_new_row(doc_id, only, next(iter(by_hash.values()), None),
                                    next(iter(by_key.values()), None)))
        elif row["deleted_at"] is not None:
            for key in {k for k in by_key if _norm(k) == row["user_email"]} | (
                    {row["user_email"]} if user_hash(row["user_email"]) in by_hash else set()):
                counts["deletions_finished"] += await asyncio.to_thread(_remove_content, key, doc_id)
        elif only is not None and only != _norm(row["user_email"]):
            # converge_emails.py ran while the service did, and an old key was
            # written after it had passed the table.
            moved.append((only, doc_id, row["user_email"]))

    for start in range(0, len(new), BACKFILL_BATCH):
        async with chat_store.write_txn() as txn:
            for values in new[start:start + BACKFILL_BATCH]:
                # The project may have been deleted since the index was read.
                cur = await txn.execute(
                    "INSERT OR IGNORE INTO documents (id, user_email, filename, conversation_id, "
                    "project_id, created_at, updated_at) VALUES (?,?,?,?,"
                    "(SELECT id FROM projects WHERE id = ? AND user_email = ?),?,?)", values)
                counts["added"] += cur.rowcount
        await asyncio.sleep(0)
    if moved:
        async with chat_store.write_txn() as txn:
            for values in moved:
                cur = await txn.execute("UPDATE documents SET user_email = ? WHERE id = ? "
                                        "AND user_email = ? AND deleted_at IS NULL", values)
                counts["owner_corrected"] += cur.rowcount
    if swept := await asyncio.to_thread(_sweep_parsed):
        counts["texts_removed"] = swept
    logger.info("documents backfill: %s", dict(counts) or "nothing to do")
    return dict(counts)


async def _backfill_logged() -> None:
    try:
        await backfill()
    except Exception:
        logger.exception("documents backfill stopped, will continue at the next start")


def start_backfill() -> asyncio.Task:
    """Run the backfill beside the service. Keep the returned task."""
    return asyncio.create_task(_backfill_logged())
