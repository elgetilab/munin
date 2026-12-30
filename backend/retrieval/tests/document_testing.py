"""Shared by test_document_access.py and test_document_model_right.py: a store as
it looked before the documents table, with every case the backfill meets, and
what each user sees of it.

data/document_store_before_c1.json is the output of the code before that table
on this store. To make it again:

    git show 74e8a31a:backend/retrieval/document_store.py > <new folder>/document_store.py
    python3 tests/document_testing.py --record <new folder>
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE / "sample_extension")]
if sys.argv[1:2] == ["--record"]:
    sys.path.insert(0, sys.argv[2])     # the old document_store
_DIR = tempfile.mkdtemp(prefix="munin-test-documents-")
os.environ["CHATS_DB_PATH"] = os.path.join(_DIR, "chats.db")
os.environ["USER_DOCS_DIR"] = os.path.join(_DIR, "user_docs")
os.environ["MUNIN_SOURCE_LEDGER"] = "off"
os.environ["MUNIN_CITECHECK"] = "off"

import chat_store  # noqa: E402
import document_access as DA  # noqa: E402
import document_store as DS  # noqa: E402
import extension_loader  # noqa: E402
import withhold_ext  # noqa: E402

RECORDED = HERE / "data" / "document_store_before_c1.json"

# An account number, another one, and an address that upgrade.sh found no account for.
ANN, BEN, CARA = "u1", "u2", "Cara@Example.org"
GHOST = "u9"        # has files, but no chat, project or index point
USERS = (ANN, BEN, CARA, GHOST)
QUERY = "enzyme buffer zebra"
PNG = b"\x89PNG\r\n\x1a\n"


def doc(n: int) -> str:
    return f"doc_{n:012x}"


# number: (users whose folder has it, users whose points have it, file, text, chat, project)
STORE = {
    1: ([ANN], [ANN], "ann-paper.txt", "zebra enzyme kinetics measured by ann", "c-ann", "p-ann"),
    2: ([ANN], [], "ann-gel.png", None, None, None),
    3: ([], [ANN], "ann-lost-file.txt", "buffer recipe of ann without a file", None, None),
    4: ([ANN], [], "ann-scan.pdf", None, None, None),
    5: ([ANN], [ANN], "ann-old-project.txt", "enzyme from a project that is gone", None, "p-gone"),
    6: ([BEN], [BEN], "ben-notes.txt", "zebra buffer notes of ben", "c-ben", None),
    7: ([BEN], [], "ben-plate.xlsx", None, None, None),
    # Uploaded with the id of another user's chat and project: those come from the client.
    8: ([BEN], [BEN], "ben-forged.txt", "enzyme zebra forged by ben", "c-ann", "p-ann"),
    9: ([CARA], [CARA], "cara.txt", "zebra zebra enzyme of cara", None, None),
    10: ([GHOST], [], "ghost.txt", None, None, None),
    # Moved by hand: folder and points disagree, or two folders have the id.
    11: ([ANN], [BEN], "torn.txt", "enzyme buffer torn apart", None, None),
    12: ([ANN, BEN], [ANN, BEN], "twice.txt", "zebra held twice", None, None),
}
DOCS = [doc(n) for n in STORE]
RECORDED_OWNER = {1: ANN, 2: ANN, 3: ANN, 4: ANN, 5: ANN, 6: BEN, 7: BEN, 8: BEN, 9: CARA.lower()}


def words(text, add_special_tokens=False, **_):
    """Stands in for a tokenizer: a token per word, and one mark before and after."""
    spans = [m.span() for m in re.finditer(r"\w+|[^\w\s]", text)]
    return {"offset_mapping": [(0, 0), *spans, (0, 0)] if add_special_tokens else spans}


class Encoder:
    """Bag of words by hash, so that equal texts give equal vectors everywhere."""
    passage_tokenizer = staticmethod(words)

    def __init__(self, name: str = "bge-base"):
        self.dim = DA.doc_index.INDEXES[name].dim

    def encode(self, texts, show_progress_bar=False):
        import numpy as np
        one = isinstance(texts, str)
        out = np.zeros((1 if one else len(texts), self.dim), dtype="float32")
        for row, text in zip(out, [texts] if one else texts):
            for word in re.findall(r"\w+", text.lower()):
                row[int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dim] += 1
        return out[0] if one else out


def stored(user: str, doc_id: str) -> str:
    """The folder, built here a second time on purpose."""
    return os.path.join(DA.USER_DOCS_DIR, hashlib.sha256(user.lower().encode()).hexdigest()[:16], doc_id)


def content(name: str, text) -> bytes:
    return (text or f"bytes of {name}").encode() if not name.endswith(".png") else PNG + name.encode()


async def build(client) -> None:
    from qdrant_client.http import models as qm
    DA.ensure_collection()
    points = []
    for n, (folders, keys, name, text, chat, project) in STORE.items():
        for user in folders:
            os.makedirs(stored(user, doc(n)))
            path = os.path.join(stored(user, doc(n)), name)
            Path(path).write_bytes(content(name, text))
            os.utime(path, (1_700_000_000 + n, 1_700_000_000 + n))
        for user in keys:
            points.append(qm.PointStruct(
                id=len(points) + 1, vector=Encoder().encode(text).tolist(),
                payload={"user_email": user, "conversation_id": chat, "project_id": project,
                         "document_id": doc(n), "filename": name, "chunk_index": 0, "chunk_text": text,
                         "total_chunks": 1, "upload_time": f"2026-10-{n:02d}T00:00:00Z"}))
    client.upsert(DA.WRITTEN[0].collection, points)
    now = "2026-10-01T00:00:00Z"
    async with chat_store.write_txn() as db:
        for cid, user in (("c-ann", ANN), ("c-ben", BEN)):
            await db.execute("INSERT INTO conversations (id, user_email, persona, created_at, updated_at) "
                             "VALUES (?, ?, 'chat', ?, ?)", (cid, user, now, now))
        await db.execute("INSERT INTO projects (id, user_email, name, created_at, updated_at) "
                         "VALUES ('p-ann', ?, 'p', ?, ?)", (ANN, now, now))
        # A client writes this column: it must never make somebody an owner.
        await db.execute(
            "INSERT INTO messages (id, conversation_id, index_in_conversation, role, content, attachments, "
            "created_at) VALUES ('m1', 'c-ben', 0, 'user', 'x', ?, ?)",
            (json.dumps([{"document_id": doc(n), "filename": "mine.txt"} for n in (1, 10)]), now))


async def snapshot() -> dict:
    """What every user lists, finds and opens."""
    out = {}
    for user in USERS:
        opened = {}
        for i in [*DOCS, "doc_ffffffffffff", "..", f"../{os.path.basename(os.path.dirname(stored(BEN, 'x')))}/{doc(6)}"]:
            old = getattr(DS, "get_document_file_path", None)
            path = old(user, i) if old else await DA.file_path(user, i)
            opened[i[-15:]] = path and os.path.relpath(path, DA.USER_DOCS_DIR)
        count = DS.count_project_documents(user, "p-ann")
        found = {name: await DS.search_user_docs(QUERY, user, top_k=10, **kw) for name, kw in {
            "all": {}, "project": {"project_id": "p-ann"}, "other project": {"project_id": "p-none"},
            "project only": {"project_id": "p-none", "project_fallback": False},
            "chat": {"conversation_id": "c-ann"}}.items()}
        for answer in found.values():
            for hit in answer["results"]:
                hit["score"] = round(hit["score"], 4)
            answer["results"].sort(key=lambda h: (-h["score"], h["document_id"]))
        listed = {name: sorted(await DS.list_documents(user, c), key=lambda d: d["document_id"])
                  for name, c in (("all", None), ("chat", "c-ann"))}
        out[user] = {"list": listed, "search": found, "open": opened,
                     "project_count": await count if inspect.isawaitable(count) else count}
    return json.loads(json.dumps(out))


def use_check(on: bool = True) -> None:
    """With or without the sample extension's document check."""
    withhold_ext.reset()
    extension_loader.document_checks[:] = [withhold_ext.may_go_to_model] if on else []


def run(body, *, store: bool = True):
    """Run an async test on its own database, folder and in-memory index."""
    from qdrant_client import QdrantClient

    async def go():
        tmp = tempfile.mkdtemp(dir=_DIR)
        client = QdrantClient(":memory:")
        chat_store._db = None
        chat_store.CHATS_DB_PATH = os.path.join(tmp, "chats.db")
        DA.USER_DOCS_DIR = os.path.join(tmp, "user_docs")
        DA.OCR_CACHE_DIR = os.path.join(tmp, "ocr_cache")
        DA.PARSED_DIR = os.path.join(tmp, "user_docs_parsed")
        os.makedirs(DA.USER_DOCS_DIR)
        os.makedirs(DA.OCR_CACHE_DIR)
        DA.get_qdrant = lambda: client
        DS.get_doc_encoder = lambda name="bge-base": Encoder(name)
        if hasattr(DS, "get_document_file_path"):       # the old code
            DS.USER_DOCS_DIR, DS.get_qdrant = DA.USER_DOCS_DIR, DA.get_qdrant
        if hasattr(DS, "_ocr_place"):       # a lock belongs to one event loop, and each test has its own
            DS._ocr_place = asyncio.Semaphore(1)
            DS._ocr_turns.clear()
        use_check(False)
        await chat_store.init_db()
        try:
            if store:
                await build(client)
            return await body()
        finally:
            await chat_store.close_db()     # its thread would keep the process alive
    return asyncio.run(asyncio.wait_for(go(), 60))


async def rows(sql: str = "SELECT * FROM documents ORDER BY id", *params) -> list[dict]:
    cur = await (await chat_store.get_db()).execute(sql, params)
    return [dict(r) for r in await cur.fetchall()]


def points_of(doc_id: str) -> list[dict]:
    return [p for p in DA.scroll_points() if p["document_id"] == doc_id]


def main(namespace: dict) -> int:
    import traceback
    failed = 0
    for name, fn in list(namespace.items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except Exception:
                failed += 1
                print(f"[FAIL] {name}")
                traceback.print_exc()
    return 1 if failed else 0


if __name__ == "__main__":
    assert hasattr(DS, "get_document_file_path"), "this is not the old document_store"
    RECORDED.parent.mkdir(exist_ok=True)
    RECORDED.write_text(json.dumps(run(snapshot), indent=1, sort_keys=True) + "\n", "utf-8")
    print("wrote", RECORDED)
