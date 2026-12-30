#!/usr/bin/env python3
"""
backfill_user_docs.py — re-embed uploaded documents that are on disk but
missing from the search index. With a second index (DOC_ENCODER_SECOND) they go into
both; to fill or compare two indexes use reindex_user_docs.py.

WHY. `upload_document` writes the file to disk first and embeds second, and
until 2026-09-01 an extraction that produced nothing returned status "stored"
with no log line, indistinguishable from an image upload. The DOCX reader read
only `document.paragraphs`, so every .docx whose content lived in a TABLE
extracted to zero characters: valid file, successful-looking upload, invisible
to `search_user_docs`, silent everywhere. Six documents belonging to one user
sat that way for three months. The extractor is fixed; this recovers what was
lost while it was broken, and stays useful for the next extraction gap.

Idempotent. A document that already has points in the searched index is skipped, so
re-running costs one scroll and nothing else.

TWO LIMITS, both inherent rather than incidental:

  * `conversation_id` and `project_id` come from the document's record. For a document
    from before the records (2026-12) without points they are NOT recoverable: they were
    only in the Qdrant payload, never on disk, so it comes back user-global. `search_user_docs`
    falls back from project to user-global, so such a document is still found, just not
    preferred inside its project. Re-uploading is the only way to restore project scope.
  * A user's email is recovered by hashing every email in the index and
    matching it against the directory name (the directory is
    sha256(email)[:16], one-way). A user whose every document failed to embed
    therefore has no resolvable email and is reported, not guessed. Pass
    --email to handle that case explicitly.

`backend/scripts/` is not baked into the image, so copy the script in and run
it in the retrieval container, which already has the deps, the BGE model, the
store mounted and the right QDRANT_HOST.

    docker cp backend/scripts/maintenance/backfill_user_docs.py \\
      munin-retrieval:/tmp/backfill_user_docs.py
    docker exec munin-retrieval python /tmp/backfill_user_docs.py --dry-run
    docker exec munin-retrieval python /tmp/backfill_user_docs.py

Environment:
    QDRANT_HOST / QDRANT_PORT   as the retrieval service uses
    USER_DOCS_DIR               inherited from document_access, so it matches
                                the service (/data/user_docs in the container)

CLI:
    --dry-run          report what would be embedded, write nothing
    --ocr              also OCR PDFs that have no text layer (needs ocrmypdf;
                       present in the retrieval image since 2026-09-01). New
                       uploads OCR themselves in the background, so this is for
                       documents that predate that path, or whose OCR was
                       interrupted by a restart. reread_scans.py does this too,
                       and also single scanned pages and other languages.
    --prune-ocr-cache  delete OCR'd copies whose source document no longer
                       exists. Deletion evicts the cache entry since
                       2026-09-02; this clears what earlier deletions left
                       behind, and each orphan is a readable copy of a
                       document its owner already deleted.
    --email EMAIL      resolve directories for this address explicitly
                       (repeatable; needed only for users with no indexed docs)
    --user-hash HASH   restrict the run to one user directory
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "retrieval"))

import chat_store  # noqa: E402
import document_access as DA  # noqa: E402
import document_store as DS  # noqa: E402

# Take the store location from document_access rather than re-deriving it: the
# service reads USER_DOCS_DIR from the environment and it differs between the
# host (/opt/munin/data/user_docs) and the container (/data/user_docs). A second
# default here is a way to scan an empty directory and report "nothing to do".
USER_DOCS_DIR = DA.USER_DOCS_DIR


def _indexed_documents() -> tuple[set[str], dict[str, str]]:
    """(document_ids already embedded, {email_hash: email}) from Qdrant."""
    if DA.get_qdrant() is None:
        raise SystemExit("Qdrant unavailable; refusing to run")
    doc_ids: set[str] = set()
    emails: dict[str, str] = {}
    for payload in DA.scroll_points(fields=["document_id", "user_email"], page=1000):
        if payload.get("document_id"):
            doc_ids.add(payload["document_id"])
        email = payload.get("user_email")
        if email:
            emails[DA.user_hash(email)] = email
    return doc_ids, emails


async def _candidates(embedded: set[str], only_hash: str | None) -> list[dict]:
    """Every on-disk TEXT document with no points in the index."""
    out: list[dict] = []
    if not os.path.isdir(USER_DOCS_DIR):
        raise SystemExit(f"{USER_DOCS_DIR} does not exist")
    for user_hash in sorted(os.listdir(USER_DOCS_DIR)):
        if only_hash and user_hash != only_hash:
            continue
        user_dir = os.path.join(USER_DOCS_DIR, user_hash)
        if not os.path.isdir(user_dir):
            continue
        for doc_id in sorted(os.listdir(user_dir)):
            doc_dir = os.path.join(user_dir, doc_id)
            if not os.path.isdir(doc_dir) or doc_id in embedded:
                continue
            files = os.listdir(doc_dir)
            if not files:
                continue
            filename = files[0]
            ext = os.path.splitext(filename)[1].lower()
            if ext not in DS.SUPPORTED_TEXT_EXT:
                continue  # images are correctly unembedded
            path = os.path.join(doc_dir, filename)
            # Not DS.parsed: that keeps the result, and --dry-run writes nothing.
            doc = DA.load_parsed(path) or await DS.docparse_run.parse(path, ext)
            text = doc.index_text()
            out.append({
                "user_hash": user_hash,
                "document_id": doc_id,
                "filename": filename,
                "ext": ext,
                "bytes": os.path.getsize(path),
                "status": doc.status,
                "text": text,
                "doc": doc,
                "path": path,
            })
    return out


async def _embed(row: dict, user_email: str) -> int:
    """Index one document. Returns the number of points written."""
    encoder = DS.get_doc_encoder(DA.WRITTEN[0].encoder)
    DA.ensure_collection()   # raises when the index was built with another encoder
    if DA.get_qdrant() is None or encoder is None:
        raise SystemExit("Qdrant or the encoder unavailable; refusing to write")
    # Upload time is taken from the FILE, not from now: the document was
    # uploaded when the user uploaded it, and list_documents sorts on this.
    try:
        upload_time = DA._iso(os.path.getmtime(row["path"]))
    except OSError:
        upload_time = DS._iso_now()
    record = (await DA._rows([row["document_id"]])).get(row["document_id"]) or {}
    return await DS.index_document(
        row["doc"], user_email, row["document_id"], row["filename"], upload_time,
        record.get("conversation_id"), record.get("project_id"),
        # Marks a recovered document, so a future audit can tell these
        # apart from documents that embedded correctly on upload.
        {"backfilled": True})


def _prune_ocr_cache(dry_run: bool) -> None:
    """Delete cached OCR output with no surviving source document.

    The cache is content-addressed, so the live set is derived by hashing every
    PDF still on disk; anything else in the cache belongs to a document that
    was deleted, and is a readable copy of content its owner asked to remove.
    """
    cache = DA.OCR_CACHE_DIR
    if not os.path.isdir(cache):
        print(f"\nOCR cache {cache} does not exist, nothing to prune")
        return

    live: set[str] = set()
    for user_hash in os.listdir(USER_DOCS_DIR):
        user_dir = os.path.join(USER_DOCS_DIR, user_hash)
        if not os.path.isdir(user_dir):
            continue
        for doc_id in os.listdir(user_dir):
            doc_dir = os.path.join(user_dir, doc_id)
            if not os.path.isdir(doc_dir):
                continue
            for entry in os.listdir(doc_dir):
                if not entry.lower().endswith(".pdf"):
                    continue
                try:
                    with open(os.path.join(doc_dir, entry), "rb") as f:
                        live.add(DA.ocr_digest(f.read()))
                except OSError:
                    continue

    orphans, freed, n_cached = [], 0, 0
    for name in sorted(os.listdir(cache)):
        if not name.endswith("_ocr.pdf"):
            continue
        n_cached += 1
        if name.split("_")[0] in live:
            continue
        path = os.path.join(cache, name)
        try:
            freed += os.path.getsize(path)
        except OSError:
            pass
        orphans.append(path)

    # Three different counts, and conflating them is how a reader concludes the
    # cache is 176 files when it holds 3. `live` is every PDF on disk, i.e.
    # every key the cache COULD hold; most were never OCR'd because they had a
    # text layer.
    print(f"\nOCR cache {cache}: {n_cached} cached file(s), {len(orphans)} "
          f"orphaned ({freed / 1e6:.1f} MB). {len(live)} PDFs on disk could "
          f"legitimately have an entry.")
    for path in orphans:
        if dry_run:
            print(f"    [would delete] {os.path.basename(path)}")
            continue
        try:
            os.unlink(path)
            print(f"    [deleted] {os.path.basename(path)}")
        except OSError as e:
            print(f"    [error] {os.path.basename(path)}: {e}")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ocr", action="store_true")
    ap.add_argument("--prune-ocr-cache", action="store_true")
    ap.add_argument("--email", action="append", default=[])
    ap.add_argument("--user-hash")
    args = ap.parse_args()

    embedded, emails = _indexed_documents()
    for email in args.email:
        emails[DA.user_hash(email)] = email
    print(f"index holds {len(embedded)} embedded documents "
          f"across {len(emails)} resolvable users")

    rows = await _candidates(embedded, args.user_hash)
    # A deletion that could not remove the files leaves them behind for the
    # service's next start. They are not to be indexed again.
    rows = [r for r in rows if r["user_hash"] not in emails
            or await DA.may_read(emails[r["user_hash"]], r["document_id"])]
    recoverable = [r for r in rows if r["text"].strip() and r["user_hash"] in emails]
    unresolved = [r for r in rows if r["text"].strip() and r["user_hash"] not in emails]
    empty = [r for r in rows if not r["text"].strip()]

    print(f"\nunembedded text documents on disk: {len(rows)}")
    print(f"  recoverable:              {len(recoverable)}")
    print(f"  no resolvable user email: {len(unresolved)}")
    print(f"  still extract to nothing: {len(empty)}")

    # A PDF that extracts to nothing has page images and no text layer, so OCR
    # is the fix rather than a parser change. Split it out: an .md or .docx in
    # this bucket means something else is wrong and OCR will not help it.
    ocr_targets = [r for r in empty
                   if r["ext"] == ".pdf" and r["status"] == "ok" and r["user_hash"] in emails]
    for r in empty:
        if r in ocr_targets and args.ocr:
            continue
        hint = (f"could not be read: {r['status']}" if r["status"] != "ok"
                else "no text layer; re-run with --ocr" if r["ext"] == ".pdf"
                else "extracts to nothing and is not a PDF; OCR will not help")
        print(f"    [empty]  {r['user_hash']}/{r['document_id']} {r['ext']} "
              f"bytes={r['bytes']} — {hint}")
    for r in unresolved:
        print(f"    [no-email] {r['user_hash']}/{r['document_id']} {r['ext']} "
              f"chars={len(r['text'])}: pass --email for this user")

    written = 0
    for r in recoverable:
        email = emails[r["user_hash"]]
        label = (f"{r['user_hash']}/{r['document_id']} {r['ext']} "
                 f"chars={len(r['text'])}")
        if args.dry_run:
            print(f"    [would embed] {label}")
            continue
        n = await _embed(r, email)
        written += n
        print(f"    [embedded] {label} points={n}")

    ocr_written = 0
    if args.ocr and ocr_targets:
        if not DS.ocr_available():
            print("\n  --ocr requested but ocrmypdf is not on PATH; run this "
                  "inside the retrieval container, which ships it")
        else:
            print(f"\nOCR pass over {len(ocr_targets)} PDF(s) with no text layer:")
            for r in ocr_targets:
                label = f"{r['user_hash']}/{r['document_id']} bytes={r['bytes']}"
                if args.dry_run:
                    print(f"    [would OCR] {label}")
                    continue
                # ocr_and_embed re-reads the file, OCRs, chunks and embeds, and
                # is idempotent, so this is the same path a fresh upload takes.
                res = await DS.ocr_and_embed(
                    document_id=r["document_id"], user_email=emails[r["user_hash"]])
                ocr_written += int(res.get("chunks") or 0)
                print(f"    [{res.get('ocr')}] {label} chunks={res.get('chunks', 0)}")

    if args.prune_ocr_cache:
        _prune_ocr_cache(dry_run=args.dry_run)

    if args.dry_run:
        print(f"\ndry run: {len(recoverable)} documents would be embedded"
              + (f", {len(ocr_targets)} would be OCR'd" if args.ocr else ""))
    else:
        print(f"\nwrote {written} points for {len(recoverable)} documents"
              + (f", plus {ocr_written} points from OCR" if args.ocr else ""))
    return 0


async def _main() -> int:
    try:
        return await main()
    finally:
        await chat_store.close_db()   # its thread would keep the process alive


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
