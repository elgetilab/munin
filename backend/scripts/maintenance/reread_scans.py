#!/usr/bin/env python3
"""
reread_scans.py: read the scanned pages of uploaded PDFs that OCR has not read with the
languages and the version in use, and put them into every search index.

It finds three kinds of documents:
    * scans read in another language: before 1.1.0 that was always English, and later it is
      every scan from before a change of OCR_LANGUAGES;
    * PDFs in which only some pages are scans. Before 1.1.0 those pages were not read;
    * scans that were not read, or not to the end, because the service stopped, the time was
      over or OCR failed. It goes on after the last page that was read.

Runs beside the service, one document at a time. Stop it and start it again as you like: what
is done is not done twice. A page keeps its old text until there is a new one. Prints counts only:
no ids, names or text. Exit code 1 if something failed or was read only partly; run it again then.

    docker cp backend/scripts/maintenance/reread_scans.py munin-retrieval:/tmp/
    docker exec munin-retrieval python /tmp/reread_scans.py --dry-run
    docker exec munin-retrieval python /tmp/reread_scans.py

    --dry-run   only count. PDFs that an older version read are opened for that, which takes
                about as long as an upload each. Nothing is stored.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import Counter

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "retrieval"))

import chat_store  # noqa: E402
import document_access as DA  # noqa: E402
import document_store as DS  # noqa: E402

FIELDS = ["conversation_id", "project_id", "upload_time"]


async def documents() -> tuple[list[tuple[str, str, str]], int]:
    """(user key, document id, file) of every PDF, and how many have no known user."""
    folders = await asyncio.to_thread(DA._survey_folders)
    points, _ = await asyncio.to_thread(DA._survey_points)
    db = await chat_store.get_db()
    keys = [r[0] for r in await (await db.execute(" UNION ".join(
        f"SELECT user_email FROM {t}" for t in ("documents", "conversations", "projects")))).fetchall() if r[0]]
    # Last, so that they win: points are found only under the key as it is written on them.
    key_of = {DA.user_hash(k): k for k in keys + [k for by_key in points.values() for k in by_key]}
    found, unknown = [], 0
    for doc_id, by_hash in sorted(folders.items()):
        for user_hash, path in by_hash.items():
            if not path.lower().endswith(".pdf"):
                continue
            if user_hash in key_of:
                found.append((key_of[user_hash], doc_id, path))
            else:
                unknown += 1
    return found, unknown


async def due(path: str, dry: bool) -> str | None:
    """Why this document has to be read. None: it has not."""
    kept = await asyncio.to_thread(DA.load_parsed, path)
    was_read = bool(kept and kept.meta.get("ocr") and not kept.meta.get("scans_unread"))
    if kept is None or kept.status == "ok" and "scans" not in kept.meta:
        # An older version did not look for scans.
        kept = await (DS.docparse_run.parse(path, ".pdf") if dry else DS.parse_again(path))
    if not DS.scans_due(kept.meta):
        return None
    return "read with other languages or an older version" if was_read else "with scans that were not read"


async def read(key: str, doc_id: str) -> str:
    row = (await DA._rows([doc_id])).get(doc_id)
    where = DA.search_filter(key, document_id=doc_id)
    old = next((p for i in DA.WRITTEN for p in DA.scroll_points(where, FIELDS, page=1, index=i)), {})
    # The project of the record counts even if it is empty: it was deleted then.
    chat = (row or {}).get("conversation_id") or old.get("conversation_id")
    project = row["project_id"] if row else old.get("project_id")
    out = await DS.ocr_and_embed(doc_id, key, chat, project, old.get("upload_time"))
    return out["ocr"]


async def run(dry: bool) -> int:
    if not DS.ocr_available():
        raise SystemExit("OCR is not available here, see the log of the service at its start")
    if DA.get_qdrant() is None or not await asyncio.to_thread(DA.ensure_collection):
        raise SystemExit("the index does not answer")
    pdfs, unknown = await documents()
    print(f"{len(pdfs)} PDFs. OCR reads {DS.made_with()}", flush=True)
    todo: Counter = Counter()
    done: Counter = Counter()
    for n, (key, doc_id, path) in enumerate(pdfs, 1):
        if n % 50 == 0:
            print(f"  {n} of {len(pdfs)}", flush=True)
        if not await DA.may_read(key, doc_id):      # deleted, or another user's by its record
            continue
        try:
            why = await due(path, dry)
            if why is None:
                continue
            todo[why] += 1
            if not dry:
                done[await read(key, doc_id)] += 1
        except Exception as e:      # one document must not keep the others waiting
            done["failed"] += 1
            print(f"  one failed: {type(e).__name__}", flush=True)
    for what, count in sorted(todo.items()):
        print(f"{'To read' if dry else 'Found'}: {count} {what}")
    for what, count in sorted(done.items()):
        print(f"Done: {count} {what}")
    if unknown:
        print(f"{unknown} PDFs belong to nobody known and were left alone")
    if not todo:
        print("Every scan is read.")
    return 1 if done["failed"] or done["partly"] else 0


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        return await run(args.dry_run)
    finally:
        await chat_store.close_db()   # its thread would keep the process alive


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
