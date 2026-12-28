#!/usr/bin/env python3
"""
reparse_user_docs.py: read uploaded documents again with the current parser.

Takes the documents whose text is not stored yet, was read by an older parser
version, or could not be read. The service does the same for one document when
somebody attaches it, except for text an older version read well, which it
keeps. So this is for after an upgrade, when all documents should profit.

It does NOT change the search index: search finds a document by the text it had
when it was indexed.

One document at a time, a small load beside a running service. It can be stopped
and started again: what is done is not done twice. Prints ids and counts, never
names or text.

`backend/scripts/` is not in the image, so copy it in and run it in the
retrieval container, as with backfill_user_docs.py:

    docker cp backend/scripts/maintenance/reparse_user_docs.py \\
      munin-retrieval:/tmp/reparse_user_docs.py
    docker exec munin-retrieval python /tmp/reparse_user_docs.py --dry-run
    docker exec munin-retrieval python /tmp/reparse_user_docs.py

    --dry-run          count by format and reason, write nothing
    --user-hash HASH   only this user's folder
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
import docparse  # noqa: E402
import document_access as DA  # noqa: E402
import document_store as DS  # noqa: E402


async def _deleted() -> set[str]:
    """Documents whose deletion is not finished: the service removes the rest."""
    db = await chat_store.get_db()
    cur = await db.execute("SELECT id FROM documents WHERE deleted_at IS NOT NULL")
    return {r["id"] for r in await cur.fetchall()}


def _why(path: str) -> str | None:
    """Why this document is due, None if it is not."""
    kept = DA.load_parsed(path)
    if kept is None:
        return "not stored"
    if kept.parser != docparse.PARSER:
        return "older parser"
    return None if kept.status == "ok" else f"failed before: {kept.status}"


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--user-hash")
    args = ap.parse_args()
    if not os.path.isdir(DA.USER_DOCS_DIR):
        raise SystemExit(f"{DA.USER_DOCS_DIR} does not exist")

    deleted = await _deleted()
    due: Counter = Counter()
    results: Counter = Counter()
    for user_hash in sorted(os.listdir(DA.USER_DOCS_DIR)):
        folder = os.path.join(DA.USER_DOCS_DIR, user_hash)
        if (args.user_hash and user_hash != args.user_hash) or not os.path.isdir(folder):
            continue
        for doc_id in sorted(os.listdir(folder)):
            if doc_id in deleted or not os.path.isdir(os.path.join(folder, doc_id)):
                continue
            path = next((e.path for e in os.scandir(os.path.join(folder, doc_id)) if e.is_file()), None)
            ext = os.path.splitext(path or "")[1].lower()
            if ext not in docparse.EXTENSIONS:
                continue
            why = _why(path)
            if why is None:
                continue
            due[f"{ext} {why}"] += 1
            if args.dry_run:
                continue
            doc = await DS.parse_again(path)
            results[doc.status] += 1
            hidden = sum(doc.meta.get("hidden", {}).values())
            print(f"  {user_hash}/{doc_id} {ext} {doc.status} blocks={len(doc.blocks)}"
                  + (f" hidden={hidden}" if hidden else "") + (f" {','.join(doc.warnings)}" if doc.warnings else ""),
                  flush=True)

    print(f"{sum(due.values())} document(s) {'would be' if args.dry_run else 'were'} read again")
    for what, n in sorted((due if args.dry_run else results).items()):
        print(f"  {what}: {n}")
    print("The search index was not changed: search uses the text from when a document was indexed.")
    return 0


async def _main() -> int:
    try:
        return await main()
    finally:
        await chat_store.close_db()   # its thread would keep the process alive


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
