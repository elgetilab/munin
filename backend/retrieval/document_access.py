"""Who may do what with an uploaded document (ADR 0014).

This is the only module that builds the path of a user's document or of its
parsed text, or queries the index of the documents; tests/test_document_access.py
enforces it. Everybody else asks here, with the account key of the caller (user_key.py).

There can be two indexes (doc_index.py). The first is searched and read, both are
written. A deletion and an unfiled project reach every index that exists, also one
that is not configured right now: nothing may come back when it is used again.

A document with a row in the ``documents`` table is judged by that row. One
without is judged as before the table existed: it belongs to the key whose
folder holds it or whose key is on its index points. That second rule stays for
good, so nothing depends on ``backfill`` being finished, and files added by an
older version or by an operator keep working.

A document can be in one collection of its owner (document_collections.py), and then the
readers of that collection may read it. Its index points carry the collection, not the
readers, so a change of readers changes no point. The points only narrow the search: every
hit is judged by the records again. A document without a record is never shared.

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
from itertools import islice
from typing import Any, Iterable, Iterator, Optional

import accounts
import chat_store
import doc_index
import doc_keywords
import docparse
import document_collections
import extension_loader
import own_model
from database import get_qdrant
from doc_index import DocIndex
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
# The index that is searched, and after it the second one if there is one.
WRITTEN: tuple[DocIndex, ...] = doc_index.chosen()
UPSERT_POINTS = 256     # the server takes 32 MB per request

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


@dataclass(frozen=True)
class Shared:
    """Where a document of somebody else comes from, to be shown with it."""
    owner: str
    collection: str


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


def ocr_cache_path(file_bytes: bytes, made_with: str, last: int) -> str:
    """Where the OCR copy of these bytes lies, made with these languages and this version
    (doc_ocr.made_with), with the scans up to page ``last`` read. The same bytes uploaded
    twice are read once."""
    return os.path.join(OCR_CACHE_DIR, f"{ocr_digest(file_bytes)}_{made_with}_{last}_ocr.pdf")


def ocr_copy(file_bytes: bytes, made_with: str) -> tuple[str, int]:
    """The copy that is there and its last page that was read. ("", 0) without one."""
    try:
        names = os.listdir(OCR_CACHE_DIR)
    except FileNotFoundError:
        return "", 0
    start = f"{ocr_digest(file_bytes)}_{made_with}_"
    pages = [n[len(start):-len("_ocr.pdf")] for n in names if n.startswith(start) and n.endswith("_ocr.pdf")]
    last = max((int(p) for p in pages if p.isdecimal()), default=0)
    return (ocr_cache_path(file_bytes, made_with, last), last) if last else ("", 0)


def ocr_digest(file_bytes: bytes) -> str:
    """How the name of every copy of these bytes begins, before 1.1.0 too."""
    return hashlib.sha256(file_bytes).hexdigest()[:16]


def evict_ocr_cache(file_bytes: bytes, but: str = "") -> bool:
    """Drop the OCR copies of a document that is being deleted, except ``but``. True if one went.

    A copy holds the full content as searchable text, so leaving it means a
    readable copy of a deleted document stays on the server. If two users
    uploaded identical bytes this evicts the entry of both. That is fine: it is
    derived data, and the surviving document is already embedded.
    """
    gone = False
    try:
        for entry in os.listdir(OCR_CACHE_DIR):
            path = os.path.join(OCR_CACHE_DIR, entry)
            if entry.startswith(ocr_digest(file_bytes) + "_") and path != but:
                os.unlink(path)
                logger.info("evicted OCR cache entry %s", entry)
                gone = True
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("could not evict OCR cache entries: %s", e)
    return gone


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


class IndexFailed(Exception):
    """The index gave no answer, which is not the same as "no such point"."""


# What is filtered by. The type and the time are for the filters of the coming file search:
# Qdrant's graph takes only those into account that were there when it was built.
_FILTERED = {1: {"user_email": "keyword", "conversation_id": "keyword", "document_id": "keyword",
                 "collection_id": "keyword"}}
_FILTERED[2] = {**_FILTERED[1], "project_id": "keyword", "type": "keyword", "upload_time": "datetime"}


def _ensure(index: DocIndex, existing: set[str]) -> None:
    from qdrant_client.http import models as qm
    qdrant = get_qdrant()
    if index.collection not in existing:
        sparse = {doc_keywords.VECTOR: qm.SparseVectorParams(modifier=qm.Modifier.IDF)} if index.keywords else None
        qdrant.create_collection(
            collection_name=index.collection,
            vectors_config=qm.VectorParams(size=index.dim, distance=qm.Distance.COSINE),
            sparse_vectors_config=sparse, metadata=index.metadata)
        logger.info("Created Qdrant collection: %s", index.collection)
    else:
        found = qdrant.get_collection(index.collection).config.metadata or {}
        # The first index is older than its description: without one it is as it was then.
        first = doc_index.INDEXES["bge-base"]
        assumed = first.metadata if index.collection == first.collection else {}
        built_with = {k: found.get(k, assumed.get(k)) for k in index.metadata}
        if built_with != index.metadata:
            raise WrongIndex(f"The index {index.collection} was built with {built_with}, but "
                             f"{index.metadata} is configured. Set DOC_ENCODER back, or build a new index.")
        if built_with.items() - found.items():
            qdrant.update_collection(index.collection, metadata=index.metadata)
    for name, kind in _FILTERED[index.schema].items():
        try:
            qdrant.create_payload_index(collection_name=index.collection, field_name=name,
                                        field_schema=qm.PayloadSchemaType(kind))
        except Exception:
            pass    # Index likely already exists; ignore.


def ensure_collection(indexes: Optional[tuple[DocIndex, ...]] = None) -> bool:
    """
    Create the collections of the configured indexes, or of those given, if they don't exist
    yet, with payload indexes so filtered searches are fast. Safe to call repeatedly.
    Raises WrongIndex.
    """
    qdrant = get_qdrant()
    if qdrant is None:
        logger.warning("Qdrant not available, skipping the setup of the document index")
        return False
    try:
        existing = {c.name for c in qdrant.get_collections().collections}
        for index in indexes or WRITTEN:
            _ensure(index, existing)
        return True
    except WrongIndex:
        raise
    except Exception:
        logger.exception("Failed to set up the document index")
        return False


def in_use() -> dict:
    """For the operator."""
    return {"searched": WRITTEN[0].collection, "also_written": [i.collection for i in WRITTEN[1:]]}


def _existing() -> list[DocIndex]:
    """Every index that is there, configured or not, the searched one first."""
    known = [*WRITTEN, *(i for i in doc_index.INDEXES.values() if i not in WRITTEN)]
    there = {c.name for c in get_qdrant().get_collections().collections}
    return [i for i in known if i.collection in there]


def _in_every_index(change) -> None:
    """Call ``change(collection)`` for each. One that fails does not keep it from the others."""
    failed = None
    for index in _existing():
        try:
            change(index.collection)
        except Exception as e:
            logger.warning("the index %s refused a change: %s", index.collection, type(e).__name__)
            failed = e
    if failed:
        raise failed


def search_filter(user: str, *, conversation_id: Optional[str] = None,
                  project_id: Optional[str] = None, document_id: Optional[str] = None,
                  collections: Iterable[str] = ()):
    """The only filter for a user's points. It always names the user. ``collections``: or a
    document in one of these, which are those that shared_collections gave."""
    from qdrant_client.http import models as qm
    wanted = {"user_email": user, "conversation_id": conversation_id,
              "project_id": project_id, "document_id": document_id}
    must: list = [qm.FieldCondition(key=k, match=qm.MatchValue(value=v))
                  for k, v in wanted.items() if k == "user_email" or v]
    if collections := sorted(collections):
        if conversation_id or project_id:
            # Both come from the client that uploaded, so somebody else's can name them too.
            raise ValueError("a chat or a project has only the user's own documents")
        must[0] = qm.Filter(should=[must[0], qm.FieldCondition(
            key="collection_id", match=qm.MatchAny(any=collections))])
    return qm.Filter(must=must)


def query_points(question: str, vector: list, where: Any, limit: int) -> list:
    """The best passages, by meaning and, if the index has them, by keywords. Both
    lists are asked for with the same filter."""
    index = WRITTEN[0]

    def ask(query: Any, using: Optional[str], limit: int) -> list:
        return get_qdrant().query_points(
            collection_name=index.collection, query=query, using=using, query_filter=where,
            limit=limit, with_payload=True).points
    if not index.keywords:
        return ask(vector, None, limit)
    depth = max(doc_keywords.DEPTH, limit)
    words = doc_keywords.query_vector(question)
    return doc_keywords.merge(ask(vector, None, depth),
                              ask(words, doc_keywords.VECTOR, depth) if words else [], limit)


def scroll_points(where: Any = None, fields: Any = True, page: int = 256,
                  index: Optional[DocIndex] = None) -> Iterator[dict]:
    """The payloads of all points that match, in the searched index or the given one."""
    qdrant, offset = get_qdrant(), None
    while True:
        points, offset = qdrant.scroll(
            collection_name=(index or WRITTEN[0]).collection, scroll_filter=where, limit=page,
            offset=offset, with_payload=fields, with_vectors=False)
        for p in points:
            yield p.payload or {}
        if offset is None:
            return


def count_points(user: str, doc_id: str, index: Optional[DocIndex] = None) -> int:
    """How many chunks of this document are in the index. 0 means unsearchable.
    Raises IndexFailed."""
    if not doc_id:
        return 0
    qdrant = get_qdrant()
    if qdrant is None:
        raise IndexFailed("no index")
    try:
        res = qdrant.count(collection_name=(index or WRITTEN[0]).collection, exact=True,
                           count_filter=search_filter(user, document_id=doc_id))
        return int(getattr(res, "count", 0))
    except Exception as e:
        logger.warning("counting the points of %s failed: %s", doc_id, e)
        raise IndexFailed(str(e)) from e


def _one_point(user: str, doc_id: str) -> Optional[dict]:
    """The payload of one point of this user's document, without its text. None:
    there is none. Raises IndexFailed when that could not be found out."""
    qdrant = get_qdrant()
    if qdrant is None:
        raise IndexFailed("no index")
    try:
        points, _ = qdrant.scroll(
            collection_name=WRITTEN[0].collection, limit=1, with_vectors=False,
            scroll_filter=search_filter(user, document_id=doc_id),
            with_payload=["filename", "conversation_id", "project_id"])
        return (points[0].payload or {}) if points else None
    except Exception as e:
        logger.warning("looking up %s in the index failed: %s", doc_id, e)
        raise IndexFailed(str(e)) from e


def _delete_from(collection: str, user: str, doc_id: str, keep: Iterable[str] = ()) -> None:
    """Remove the points of a document, except those with an id in ``keep``."""
    from qdrant_client.http import models as qm
    where = search_filter(user, document_id=doc_id)
    if keep:
        where.must_not = [qm.HasIdCondition(has_id=list(keep))]
    get_qdrant().delete(collection_name=collection, points_selector=qm.FilterSelector(filter=where))


def _delete_points(user: str, doc_id: str) -> None:
    _in_every_index(lambda collection: _delete_from(collection, user, doc_id))


def _file_points(collection: str, where: Any, value: Optional[str], field: str = "project_id") -> None:
    """Put the points into a project, or into none. The same for a chat."""
    from qdrant_client.http import models as qm
    points = qm.FilterSelector(filter=where)
    if value:
        get_qdrant().set_payload(collection_name=collection, payload={field: value}, points=points)
    else:
        get_qdrant().delete_payload(collection_name=collection, keys=[field], points=points)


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


async def shared_collections(user: Optional[str]) -> dict[str, dict]:
    """``{id: collection}`` of others whose documents the user may read."""
    return await document_collections.readable(user)


def _shared_by(row: dict, collections: dict[str, dict]) -> Optional[dict]:
    """The collection through which a document of somebody else may be read. It counts only
    if it belongs to the document's owner."""
    there = collections.get(row["collection_id"] or "")
    return there if there and row["deleted_at"] is None and there["user_email"] == _norm(row["user_email"]) else None


async def _readable(user: Optional[str], ids: Iterable[Any]) -> dict[str, dict]:
    """Those of ``ids`` the user may read, with what is known about them. ``owner`` is whose
    folder and points it has, ``shared`` the collection if that is somebody else."""
    if not user:
        return {}
    ids = list({i for i in ids if isinstance(i, str) and i})
    rows = await _rows(ids)
    out: dict[str, dict] = {}
    # Asked for an id that does not exist too, so that the time does not tell them apart.
    others = ({} if all(i in rows and _owns(rows[i], user) for i in ids)
              else await shared_collections(user))
    for doc_id in ids:
        row = rows.get(doc_id)
        if row and _owns(row, user):
            out[doc_id] = {**row, "owner": user, "shared": None}
            continue
        if row and (through := _shared_by(row, others)):
            # Their chat and project are nobody else's business; only a check gets them.
            out[doc_id] = {**row, "owner": row["user_email"], "shared": through}
            continue
        path = _stored_file(user, doc_id)
        # A check gets the chat and the project, which only the index knows here.
        point, unsure = None, False
        if path is None or checks_registered():
            try:
                point = await asyncio.to_thread(_one_point, user, doc_id)
            except IndexFailed:
                unsure = True
        # Somebody else's, or deleted. Not decided earlier: an answer that comes faster than
        # for an id that does not exist would say that there is such a document.
        if row is None and (path or point is not None):
            point = point or {}
            out[doc_id] = {"filename": os.path.basename(path) if path else point.get("filename"),
                           "conversation_id": point.get("conversation_id"),
                           "project_id": point.get("project_id"), "unsure": unsure,
                           "owner": user, "shared": None}
    return out


async def may_read(user: Optional[str], doc_id: Any) -> bool:
    return bool(await _readable(user, [doc_id]))


async def may_manage(user: Optional[str], doc_id: Any) -> bool:
    """Delete it, or take it out of its collection: the owner, and an admin if it is shared."""
    return await _manager_of(user, doc_id) is not None


async def _manager_of(user: Optional[str], doc_id: Any) -> Optional[str]:
    """The key of the document's owner if ``user`` may manage it."""
    if not user or not isinstance(doc_id, str):
        return None
    info = (await _readable(user, [doc_id])).get(doc_id)
    if info and not info["shared"]:
        return user
    row = (await _rows([doc_id])).get(doc_id)
    if row is None or row["deleted_at"] is not None or not row["collection_id"]:
        return None
    try:
        there = await document_collections.manageable(user, row["collection_id"])
    except document_collections.NotFound:
        return None
    return row["user_email"] if _shared_by(row, {there["id"]: there}) else None


async def readable(user: Optional[str], ids: Iterable[Any]) -> set[str]:
    """Those of ``ids`` the user may read, own and shared ones. For hits of a search that
    included collections."""
    return set(await _readable(user, ids))


async def shared_from(user: Optional[str], ids: Iterable[Any]) -> dict[str, Shared]:
    """For those of ``ids`` that belong to somebody else: whose they are, by name."""
    found = {i: d for i, d in (await _readable(user, ids)).items() if d["shared"]}
    names = {}
    for key in {d["owner"] for d in found.values()}:
        account = await accounts.known(key)
        names[key] = account.name if account and account.name else "another user"
    return {i: Shared(names[d["owner"]], d["shared"]["name"]) for i, d in found.items()}


async def taken_away(user: Optional[str], ids: Iterable[Any]) -> set[str]:
    """Those of ``ids`` that belong to somebody else and that the user may not read now. For
    copies made when it was allowed. An own document that was deleted is not among them."""
    rows = await _rows(ids)
    others = {i for i, r in rows.items() if not user or _norm(r["user_email"]) != _norm(user)}
    return others - await readable(user, others) if others else set()


async def drop_unreadable(user: str, ids: Iterable[Any]) -> list:
    """Of ids that this user's index filter or folder gave, those still there: the index
    and the disk can lag behind a deletion. Only for a filter without collections: an id
    without a record passes, because the filter named the user."""
    ids = list(ids)
    rows = await _rows(ids)
    return [i for i in ids if i not in rows or _owns(rows[i], user)]


async def own_documents(user: str) -> dict[str, dict]:
    """``{id: {filename, project_id}}`` of the user's documents, newest first, without
    asking the index. One without a record and without a file is only there, so it is
    not in this list."""
    cur = await (await chat_store.get_db()).execute(
        "SELECT id, filename, project_id, created_at FROM documents WHERE user_email = ? AND deleted_at IS NULL",
        (_norm(user),))
    out = {r["id"]: dict(r) for r in await cur.fetchall()}
    on_disk = await asyncio.to_thread(scan_folder, user)
    rows = await _rows(on_disk)
    out.update({i: {"filename": d["filename"], "project_id": None, "created_at": d["upload_time"]}
                for i, d in on_disk.items() if i not in rows})
    return dict(sorted(out.items(), key=lambda d: (d[1]["created_at"], d[0]), reverse=True))


async def collection_of(ids: Iterable[Any]) -> dict[str, str]:
    """``{id: collection}`` for the user's own documents that are in one."""
    return {i: r["collection_id"] for i, r in (await _rows(ids)).items()
            if r["collection_id"] and r["deleted_at"] is None}


async def count_in_collections(collection_ids: Iterable[str]) -> dict[str, int]:
    ids, out, db = list(collection_ids), {}, await chat_store.get_db()
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        cur = await db.execute("SELECT collection_id, COUNT(*) AS n FROM documents WHERE deleted_at IS NULL "
                               f"AND collection_id IN ({','.join('?' * len(part))}) GROUP BY collection_id", part)
        out.update({r["collection_id"]: r["n"] for r in await cur.fetchall()})
    return out


async def shared_documents(user: str) -> dict[str, dict]:
    """The same for documents of others that the user may read, newest first."""
    others = await shared_collections(user)
    ids = list(others)
    out: dict[str, dict] = {}
    db = await chat_store.get_db()
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        cur = await db.execute(
            f"SELECT * FROM documents WHERE collection_id IN ({','.join('?' * len(part))})", part)
        out.update({r["id"]: {"filename": r["filename"], "project_id": None, "created_at": r["created_at"]}
                    for r in map(dict, await cur.fetchall()) if _shared_by(r, others)})
    return dict(sorted(out.items(), key=lambda d: (d[1]["created_at"], d[0]), reverse=True))


async def file_path(user: Optional[str], doc_id: Any) -> Optional[str]:
    """The stored file, for the user and for indexing. Not for a model."""
    info = (await _readable(user, [doc_id])).get(doc_id) if isinstance(doc_id, str) else None
    return _stored_file(info["owner"], doc_id) if info else None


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


async def handed_over(user: Optional[str], ids: Iterable[Any]) -> None:
    """The running chat gets text or images of these documents. If one is shared, or was saved
    from a chat with shared text, hosted models do not get this chat from now on. Await it
    before the text goes anywhere; for_model does, unless it is told that none will."""
    ids = [i for i in ids if isinstance(i, str)]
    if user and ids and await _with_shared_text(await _readable(user, ids)):
        await own_model.mark(user)


async def _with_shared_text(known: dict[str, dict]) -> set[str]:
    return {i for i, d in known.items() if d["shared"]} | await own_model.marked_documents(known)


async def for_model(user: Optional[str], ids: Iterable[Any], text: bool = True) -> dict[Any, ForModel]:
    """For each id, whether a language model may get it, and the file if so.
    One question to the checks, however many documents. ``text`` False: only to know it. Then
    whoever shows a part of one calls handed_over."""
    ids = list(dict.fromkeys(i for i in ids if isinstance(i, str)))
    known = await _readable(user, ids)
    out = {i: ForModel("missing") for i in ids}
    paths: dict[str, Optional[str]] = {}
    for doc_id, info in known.items():
        path = _stored_file(info["owner"], doc_id)
        if not path and "id" in info:
            # A record alone is not content: an older version deleted it, say.
            try:
                if await asyncio.to_thread(_one_point, info["owner"], doc_id) is None:
                    continue
            except IndexFailed:
                continue
        paths[doc_id] = path
    allowed = await _allowed(user or "", [
        Document(id=i, filename=known[i]["filename"] or "", owner_id=known[i]["owner"],
                 conversation_id=known[i]["conversation_id"], project_id=known[i]["project_id"])
        # Asked without its chat and project, a check that goes by them could say yes.
        for i in paths if not known[i].get("unsure")])
    if paths and (sensitive := await _with_shared_text({i: known[i] for i in paths})):
        if own_model.address() is None:
            allowed = allowed - sensitive       # only a hosted model answers here
        elif text and allowed & sensitive:
            await own_model.mark(user)
    for doc_id, path in paths.items():
        name = known[doc_id]["filename"] or doc_id
        out[doc_id] = (ForModel("ok", name, path) if doc_id in allowed
                       else ForModel("withheld", name))
    return out


async def model_status(user: Optional[str], ids: Iterable[Any]) -> dict[Any, str]:
    """Only the status: it hands out nothing."""
    return {i: d.status for i, d in (await for_model(user, ids, text=False)).items()}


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


def point_id(user: str, doc_id: str, number: int) -> str:
    """The same passage always gets the same id. So a document that the service and
    reindex_user_docs.py write at the same moment is not there twice."""
    return str(uuid.uuid5(uuid.NAMESPACE_OID, f"{user}\n{doc_id}\n{number}"))


async def add_points(user: str, doc_id: str, index: DocIndex, points: Iterable,
                     project_id: Optional[str] = None) -> int:
    """Put a document's chunks into an index, in place of those it has there.
    ``project_id`` is the one the points carry. 0 if the document was deleted meanwhile.

    A new document is there whole or not at all. When one that was there cannot be
    replaced, its old points stay, because they can be the last copy of its text;
    reindex_user_docs.py sees the mixture."""
    def write() -> int:
        ensure_collection((index,))
        new = not count_points(user, doc_id, index)
        ids: list[str] = []
        todo = iter(points)
        try:
            while batch := list(islice(todo, UPSERT_POINTS)):
                get_qdrant().upsert(collection_name=index.collection, points=batch)
                ids += [p.id for p in batch]
            _delete_from(index.collection, user, doc_id, keep=ids)
        except Exception:
            try:
                if new:
                    _delete_from(index.collection, user, doc_id)
            except Exception as e:
                logger.warning("%s may be incomplete in %s: %s", doc_id, index.collection, type(e).__name__)
            raise
        return len(ids)

    n, failed = 0, None
    try:
        n = await asyncio.to_thread(write)
    except Exception as e:
        failed = e
    # After writing: a deletion marks the record before it removes the points,
    # so either it sees these points or this sees the mark. The same for a project.
    row = (await _rows([doc_id])).get(doc_id)
    if row is not None and not _owns(row, user):
        await asyncio.to_thread(_delete_from, index.collection, user, doc_id)
        return 0
    if row is not None and row["project_id"] != (project_id or None):
        await asyncio.to_thread(_file_points, index.collection,
                                search_filter(user, document_id=doc_id), row["project_id"])
    if row is not None and row["collection_id"]:
        await _mark_points(doc_id, (index,))
    if failed:
        raise failed
    return n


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
    where = qm.Filter(must=[field("document_id", doc_id)], must_not=[field("user_email", user)])
    try:
        return any(qdrant.scroll(collection_name=i.collection, limit=1, with_payload=False,
                                 with_vectors=False, scroll_filter=where)[0] for i in _existing())
    except Exception as e:
        logger.warning("looking up %s in the index failed: %s", doc_id, e)
        return False


async def delete(user: Optional[str], doc_id: Any) -> bool:
    """Delete a document. False if the user has no such document; a second
    delete of one's own succeeds and finishes what the first could not."""
    if not user or not _valid_id(doc_id):
        return False
    row = (await _rows([doc_id])).get(doc_id)
    owner = user
    if row is None or row["deleted_at"] is None:
        owner = await _manager_of(user, doc_id)
        if owner is None:
            return False
        # A mark for an id that two users hold would hide the other's file.
        if row is not None or not await asyncio.to_thread(_held_by_others, owner, doc_id):
            now = _iso()
            async with chat_store.write_txn() as db:
                # An upsert: the backfill may have added the row since.
                await db.execute(
                    "INSERT INTO documents (id, user_email, filename, created_at, updated_at, deleted_at) "
                    "VALUES (?,?,'',?,?,?) ON CONFLICT(id) DO UPDATE SET filename = '', "
                    "conversation_id = NULL, project_id = NULL, collection_id = NULL, "
                    "updated_at = excluded.updated_at, "
                    "deleted_at = excluded.deleted_at "
                    "WHERE user_email = excluded.user_email AND deleted_at IS NULL",
                    (doc_id, _norm(owner), now, now, now))
    elif _norm(row["user_email"]) != _norm(user):
        return False
    # From here on nobody sees it, whatever happens to the content.
    await asyncio.to_thread(_remove_content, owner, doc_id)
    return True


# ==============================================================================
# Collections: which documents are in them
# ==============================================================================

async def _mark_points(doc_id: str, indexes: Optional[tuple[DocIndex, ...]] = None) -> None:
    """Write the document's collection onto its points, in every index or in those given. A
    failure leaks nothing: the points only narrow the search. The next start corrects them."""
    from qdrant_client.http import models as qm
    if get_qdrant() is None:
        return

    def write(owner: str, value: Optional[str]) -> None:
        where = search_filter(owner, document_id=doc_id) if value else qm.Filter(
            must=[qm.FieldCondition(key="document_id", match=qm.MatchValue(value=doc_id))])

        def change(collection: str) -> None:
            _file_points(collection, where, value, "collection_id")
        if indexes is None:
            _in_every_index(change)
        else:
            for index in indexes:
                change(index.collection)

    try:
        while True:     # until it is what the record says: two changes can cross here
            row = (await _rows([doc_id])).get(doc_id)
            value = row["collection_id"] if row else None
            await asyncio.to_thread(write, row["user_email"] if row else "", value)
            row = (await _rows([doc_id])).get(doc_id)
            if (row["collection_id"] if row else None) == value:
                return
    except Exception as e:
        logger.warning("the points of %s do not know their collection yet: %s", doc_id, type(e).__name__)


async def put_into(user: str, doc_id: Any, collection_id: str) -> bool:
    """Put an own document into an own collection, out of the one it was in. False if there
    is no such document or collection of this user, or the document has no record yet."""
    if not user or not _valid_id(doc_id) or not isinstance(collection_id, str):
        return False
    me = _norm(user)
    async with chat_store.write_txn() as db:
        cur = await db.execute(
            "UPDATE documents SET collection_id = ?, updated_at = ? WHERE id = ? AND user_email = ? "
            "AND deleted_at IS NULL AND EXISTS (SELECT 1 FROM collections WHERE id = ? AND user_email = ? "
            "AND deleted_at IS NULL)", (collection_id, _iso(), doc_id, me, collection_id, me))
        done = cur.rowcount == 1
    if done:
        await _mark_points(doc_id)
    return done


async def take_out(user: str, doc_id: Any) -> bool:
    """Take a document out of its collection: it is private again."""
    owner = await _manager_of(user, doc_id)
    if owner is None:
        return False
    async with chat_store.write_txn() as db:
        await db.execute("UPDATE documents SET collection_id = NULL, updated_at = ? WHERE id = ? "
                         "AND user_email = ? AND deleted_at IS NULL", (_iso(), doc_id, _norm(owner)))
    await _mark_points(doc_id)
    return True


async def delete_collection(user: str, collection_id: str) -> None:
    """Delete a collection. Its documents stay, private. Raises document_collections.NotFound."""
    row = await document_collections.manageable(user, collection_id)
    now = _iso()
    async with chat_store.write_txn() as db:
        await db.execute("UPDATE collections SET deleted_at = ?, updated_at = ?, readers = '[]' WHERE id = ?",
                         (now, now, row["id"]))
        cur = await db.execute("SELECT id FROM documents WHERE collection_id = ?", (row["id"],))
        ids = [r["id"] for r in await cur.fetchall()]
        await db.execute("UPDATE documents SET collection_id = NULL, updated_at = ? WHERE collection_id = ?",
                         (now, row["id"]))
    for doc_id in ids:
        await _mark_points(doc_id)


async def _correct_points(on_points: set[tuple[str, str]]) -> int:
    """Points whose collection is not what the record says, because the index did not answer
    when it changed. ``on_points``: (document id, collection). Returns for how many documents."""
    cur = await (await chat_store.get_db()).execute(
        "SELECT id, collection_id FROM documents WHERE collection_id IS NOT NULL")
    recorded = {(r["id"], r["collection_id"]) for r in await cur.fetchall()}
    # Those of a record are all written again: some of a document's points can be missing.
    for doc_id in {i for i, _ in recorded | on_points}:
        await _mark_points(doc_id)
    return len({i for i, _ in recorded ^ on_points})


async def unfile_project(user: str, project_id: str) -> None:
    """A project was deleted: its documents stay, filed nowhere."""
    async with chat_store.write_txn() as db:
        await db.execute(
            "UPDATE documents SET project_id = NULL, updated_at = ? "
            "WHERE project_id = ? AND user_email = ?", (_iso(), project_id, _norm(user)))

    def clear() -> None:
        if get_qdrant() is not None:
            _in_every_index(lambda collection: _file_points(
                collection, search_filter(user, project_id=project_id), None))
    await asyncio.to_thread(clear)


# ==============================================================================
# Records for documents from before the table
# ==============================================================================

def _survey_points() -> tuple[dict[str, dict[str, dict]], set[tuple[str, str]]]:
    """``{document id: {user key as stored: payload}}`` over every index, and every
    (document id, collection) on a point. Raises if an index cannot be read to its end."""
    out: dict[str, dict[str, dict]] = {}
    collections: set[tuple[str, str]] = set()
    fields = ["document_id", "user_email", "filename", "conversation_id", "project_id", "upload_time", "collection_id"]
    for index in _existing():
        for p in scroll_points(fields=fields, page=1000, index=index):
            if _valid_id(p.get("document_id")) and isinstance(p.get("user_email"), str):
                out.setdefault(p["document_id"], {}).setdefault(p["user_email"], p)
                if p.get("collection_id"):
                    collections.add((p["document_id"], p["collection_id"]))
    return out, collections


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
    points, in_collections = await asyncio.to_thread(_survey_points)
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
            # Points under another key are left from a move of user keys that missed an index.
            for key in {k for k in by_key if _norm(k) == row["user_email"] or user_hash(k) not in by_hash} | (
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
    if corrected := await _correct_points(in_collections):
        counts["collections_corrected"] = corrected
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
