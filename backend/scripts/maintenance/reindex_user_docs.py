#!/usr/bin/env python3
"""
reindex_user_docs.py: put every uploaded document into every index that is written.

For the move to another index (docs/ops/DOCUMENT-INDEX.md): the service runs with
DOC_ENCODER_SECOND, so new uploads go into both, and this fills in the rest. It also
repairs: a document that is missing, incomplete, in the wrong project or made from older
text in one index is put right there, and points of deleted documents are removed.

Runs beside the service, one document at a time. Stop it and start it again as you like:
each document is looked at anew, and what is right is left alone. It takes the settings
of the container, so run it there:

    docker cp backend/scripts/maintenance/reindex_user_docs.py munin-retrieval:/tmp/
    docker exec munin-retrieval python /tmp/reindex_user_docs.py --dry-run
    docker exec munin-retrieval python /tmp/reindex_user_docs.py
    docker exec munin-retrieval python /tmp/reindex_user_docs.py --check

    --dry-run   say what would be done and from which source, write nothing
    --check     list what is missing or left over, write nothing. Exit code 1 if anything is

Where the text comes from, in this order:
    1. the stored text of the document (with the text of a scan that OCR read);
    2. its file, which is read now and the text stored;
    3. the passages in another index, joined again. For a document without a file, or
       whose file cannot be read any more. The place in the document is then not known.
       Points that are the only copy of a text are never replaced. If some of them are
       missing, the rest goes into the other index and --check keeps naming the document.
A document without text anywhere is counted and left: a picture-only PDF needs
backfill_user_docs.py --ocr.

What it compares: the number of the passages, their parser, chat and project. Not the text.

Chat and project come from the document's record, for one without a record from its old
points. Prints document ids and counts, never names, users or text.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from typing import Optional

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "retrieval"))

import chat_store  # noqa: E402
import doc_chunks  # noqa: E402
import docparse  # noqa: E402
import document_access as DA  # noqa: E402
import document_store as DS  # noqa: E402

# Stored as the parser of a text that was joined from passages of which some were missing.
WITH_GAPS = -1
FIELDS = ["filename", "conversation_id", "project_id", "chunk_index", "total_chunks", "upload_time", "parser"]
# Wrong in one of these fields: it is set, nothing is encoded again.
OTHER = {"conversation_id": "other chat", "project_id": "other project"}


async def survey() -> tuple[list[tuple[str, str]], list[str]]:
    """Every (user key, document id) that has a file or points, and the ids of files
    whose user is not known."""
    points = await asyncio.to_thread(DA._survey_points)
    folders = await asyncio.to_thread(DA._survey_folders)
    if points and not folders:
        raise SystemExit(f"no user folders in {DA.USER_DOCS_DIR}: is it mounted?")
    db = await chat_store.get_db()
    keys = [r[0] for r in await (await db.execute(" UNION ".join(
        f"SELECT user_email FROM {t}" for t in ("documents", "conversations", "projects")))).fetchall() if r[0]]
    # Last, so that they win: points are found only under the key as it is written on them.
    key_of = {DA.user_hash(k): k for k in keys + [k for by_key in points.values() for k in by_key]}
    pairs = {(key, doc_id) for doc_id, by_key in points.items() for key in by_key}
    unknown = []
    for doc_id, by_hash in folders.items():
        for user_hash in by_hash:
            if user_hash in key_of:
                pairs.add((key_of[user_hash], doc_id))
            else:
                unknown.append(doc_id)
    return sorted(pairs, key=lambda p: (p[1], p[0])), sorted(unknown)


class Document:
    """One document as it is right now."""

    def __init__(self, key: str, doc_id: str) -> None:
        self.key, self.id = key, doc_id

    async def look(self) -> "Document":
        self.row = (await DA._rows([self.id])).get(self.id)
        self.path = DA._stored_file(self.key, self.id)
        where = DA.search_filter(self.key, document_id=self.id)
        self.points = {i: await asyncio.to_thread(lambda i=i: list(DA.scroll_points(where, FIELDS, index=i)))
                       for i in DA._existing()}
        self.any = next((p[0] for p in self.points.values() if p), {})
        self.is_text = bool(self.path) and os.path.splitext(self.path)[1].lower() in docparse.EXTENSIONS
        self.kept = await asyncio.to_thread(DA.load_parsed, self.path) if self.is_text else None
        return self

    @property
    def deleted(self) -> bool:
        return self.row is not None and self.row["deleted_at"] is not None

    @property
    def somebody_elses(self) -> bool:
        return self.row is not None and not self.deleted and not DA._owns(self.row, self.key)

    @property
    def source(self) -> Optional[str]:
        if self.kept and self.kept.index_text().strip():
            return "stored text"
        if self.is_text and self.kept is None:
            return "file"
        return "old passages" if self.any else None

    def known(self, name: str) -> Optional[str]:
        """The project of the record counts even if it is empty: it was deleted then."""
        if self.row is not None and (name == "project_id" or self.row[name]):
            return self.row[name]
        return self.any.get(name)

    def has_all(self, index) -> bool:
        """Every passage of one text, perhaps some twice."""
        points = self.points.get(index, [])
        return ({p["chunk_index"] for p in points} == set(range(points[0]["total_chunks"] if points else 1))
                and len({(p["total_chunks"], p.get("parser")) for p in points}) == 1)

    def has_gaps(self, index) -> bool:
        return any(p.get("parser") == WITH_GAPS for p in self.points.get(index, []))

    def wrong(self, index) -> Optional[str]:
        """Why this document has to be written to this index. None: it is right."""
        points = self.points.get(index, [])
        if not points:
            return "missing"
        if not self.has_all(index) or len(points) != points[0]["total_chunks"]:
            return "incomplete"
        if self.has_gaps(index):
            return "made from incomplete passages"
        for name, why in OTHER.items():
            if any((p.get(name) or None) != (self.known(name) or None) for p in points):
                return why
        # The first index does not say which parser it was made with, and stays as it is.
        if index.schema > 1 and self.source == "stored text" and points[0].get("parser", 0) < self.kept.parser:
            return "older text"
        return None

    def best(self):
        """The index to take the text from when there is only that: a whole one if there is
        one, and rather one with nothing twice. A copy that an interrupted run left half
        written can have more passages than the whole."""
        def rank(index):
            points = self.points[index]
            numbers = {p["chunk_index"] for p in points}
            return (self.has_all(index) and not self.has_gaps(index), not self.has_gaps(index),
                    len(numbers) / max(p["total_chunks"] for p in points), len(numbers) - len(points))
        return max((i for i, p in self.points.items() if p), key=rank, default=None)

    async def joined(self, index) -> docparse.Parsed:
        where = DA.search_filter(self.key, document_id=self.id)
        found = {p["chunk_index"]: p["chunk_text"] for p in await asyncio.to_thread(
            lambda: list(DA.scroll_points(where, ["chunk_index", "chunk_text"], index=index)))}
        whole = self.has_all(index) and not self.has_gaps(index)
        return docparse.Parsed("ok", [docparse.Block(doc_chunks.joined([found[n] for n in sorted(found)]))],
                               parser=0 if whole else WITH_GAPS)

    def replaceable(self, indexes: list, source) -> list:
        """Those of ``indexes`` that may be written with the text of ``source``."""
        if self.has_all(source) and not self.has_gaps(source):
            # Its own points only when another index has the text by then, so it comes last.
            others = [i for i in indexes if i is not source]
            return others + [source] if others and source in indexes else others
        # With gaps: only what is missing, or an interrupted copy of the same.
        return [i for i in indexes if not self.points.get(i) or i is not source and self.has_gaps(i)
                and not self.has_all(i)]

    async def write(self, wrong: dict) -> str:
        """Returns what came out: "written", or why not. ``wrong``: {index: why}."""
        indexes = []
        for index, why in wrong.items():
            if why in OTHER.values():      # the passages are right
                for name in OTHER:
                    await asyncio.to_thread(DA._file_points, index.collection, DA.search_filter(
                        self.key, document_id=self.id), self.known(name), name)
            else:
                indexes.append(index)
        if not indexes:
            return "put into the right chat and project"
        doc = await DS.parsed(self.path) if self.is_text else docparse.Parsed("ok")
        if doc.status in docparse.NOT_STORED:
            return "not read, run this again"
        if not doc.index_text().strip():
            source = self.best()
            if source is None:
                return "no text"
            doc, indexes = await self.joined(source), self.replaceable(indexes, source)
            if not indexes:
                return "left alone, no better text is known"
        name = os.path.basename(self.path) if self.path else self.any.get("filename") or self.id
        at = self.any.get("upload_time") or (self.row or {}).get("created_at") or datetime.fromtimestamp(
            os.path.getmtime(self.path), tz=timezone.utc).isoformat().replace("+00:00", "Z")
        # Only the second kind of index stores the parser itself.
        mark = {"parser": WITH_GAPS} if doc.parser == WITH_GAPS else None
        try:
            for index in indexes:   # one by one: a failure has to be seen here
                await DS.index_document(doc, self.key, self.id, name, at, self.known("conversation_id"),
                                        self.known("project_id"), mark, indexes=(index,))
        finally:
            if self.row is None:
                # Two users hold this id, so a deletion left no mark. It removes the file and the
                # searched index first: if both are gone, it happened while this was writing.
                now = await Document(self.key, self.id).look()
                if not (now.path if self.path else now.points.get(DA.WRITTEN[0])):
                    await asyncio.to_thread(DA._delete_points, self.key, self.id)
        return "written"


async def remove(key: str, doc_id: str) -> str:
    await asyncio.to_thread(DA._delete_points, key, doc_id)
    return "removed"


async def remove_stray(key: str, doc_id: str, owners: list[str]) -> str:
    """Points under another user than the record names: a move of user keys missed an index.
    They go where the owner has the document whole."""
    stray = await Document(key, doc_id).look()
    copies = [await Document(k, doc_id).look() for k in owners]
    left = bool(stray.path)
    for index in [i for i, points in stray.points.items() if points and not stray.path]:
        if any(c.has_all(index) for c in copies):
            await asyncio.to_thread(DA._delete_from, index.collection, key, doc_id)
        else:
            left = True
    return "left under another user" if left else "removed under another user"


async def run(dry: bool, check: bool) -> int:
    if DA.get_qdrant() is None or not await asyncio.to_thread(DA.ensure_collection):
        raise SystemExit("the index does not answer")
    pairs, unknown = await survey()
    strays: list[tuple[str, str, str]] = []
    todo: Counter = Counter()
    done: Counter = Counter()
    seen: Counter = Counter()

    async def attempt(doc_id: str, work) -> None:
        """One document must not keep the others waiting."""
        try:
            done[await work] += 1
        except Exception as e:
            done["failed, run this again"] += 1
            print(f"  {doc_id} failed: {type(e).__name__}", flush=True)

    print(f"{len(pairs)} documents. Searched: {DA.WRITTEN[0].collection}. Written too: "
          + (", ".join(i.collection for i in DA.WRITTEN[1:]) or "nothing"), flush=True)
    for n, (key, doc_id) in enumerate(pairs, 1):
        doc = await Document(key, doc_id).look()
        if doc.deleted or not doc.path and not doc.any:
            left = [i.collection for i, p in doc.points.items() if p]
            if left:
                todo["left over from a deletion"] += 1
                print(f"  {doc_id} left over in {', '.join(left)}", flush=True)
                if not (dry or check):
                    await attempt(doc_id, remove(key, doc_id))
            continue
        if doc.somebody_elses:
            todo["under another user than the record"] += 1
            print(f"  {doc_id} has another user in its record", flush=True)
            strays.append((key, doc_id, doc.row["user_email"]))
            continue
        if doc.row is None and not doc.path and not doc.points.get(DA.WRITTEN[0]):
            # Its user does not see it either (document_access._readable).
            todo["perhaps left over from a deletion, look at it yourself"] += 1
            print(f"  {doc_id} has no record and no file, and is not in the searched index: left alone", flush=True)
            continue
        if doc.source is None:
            seen["without text (pictures, data files, scans that OCR did not read)"] += 1
            continue
        seen["with text"] += 1
        wrong = {i: why for i in DA.WRITTEN if (why := doc.wrong(i))}
        if not wrong:
            continue
        for index, why in wrong.items():
            todo[f"{index.collection}: {why}"] += 1
            print(f"  {doc_id} {index.collection}: {why}" + ("" if check else f", from: {doc.source}"), flush=True)
        if dry or check:
            continue
        await attempt(doc_id, doc.write(wrong))
        if n % 50 == 0:
            print(f"  {n} of {len(pairs)}", flush=True)
    if not (dry or check):      # now, because the owner's copy may have been missing before
        for key, doc_id, owner in strays:
            await attempt(doc_id, remove_stray(
                key, doc_id, [k for k, d in pairs if d == doc_id and DA._norm(k) == owner]))
    for doc_id in unknown:
        print(f"  {doc_id} belongs to nobody known: backfill_user_docs.py --email", flush=True)
    for title, counts in (("Documents", seen), ("Not right" if check else "To do", todo), ("Done", done)):
        for what, count in sorted(counts.items()):
            print(f"{title}: {count} {what}")
    for index in DA.WRITTEN:
        count = DA.get_qdrant().count(index.collection, exact=True).count
        print(f"Points: {count} in {index.collection}")
    if not todo:
        print("Everything is in place." if not unknown else
              f"Everything that has a known user is in place. {len(unknown)} files belong to nobody known.")
    open_ = todo if check else {k: v for k, v in done.items() if "run this again" in k}
    return 1 if open_ else 0


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    try:
        return await run(a.dry_run, a.check)
    finally:
        await chat_store.close_db()   # its thread would keep the process alive


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
