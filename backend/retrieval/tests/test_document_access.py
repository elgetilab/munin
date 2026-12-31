"""document_access.py (ADR 0014): one record per document and one access check.
Users see what they saw before the documents table, at every moment of the
backfill, and no module goes around the check."""
import asyncio
import importlib
import json
import os
import re
import shutil
import sys
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import document_testing as t
from document_testing import ANN, BEN, CARA, DA, DS, GHOST, USERS, chat_store, doc
from docparse_testing import pdf

EXPECTED = json.loads(t.RECORDED.read_text("utf-8"))
REPO = Path(__file__).resolve().parents[3]


# --- the index and its encoder ----------------------------------------------------------

def test_the_index_keeps_its_encoder_and_refuses_another():
    async def body():
        def kept():
            return DA.get_qdrant().get_collection(DA.WRITTEN[0].collection).config.metadata
        assert kept() == {"encoder": "bge-base", "query_prefix": "", "schema": 1}
        assert DA.ensure_collection() and kept() == DA.WRITTEN[0].metadata
        before = await t.snapshot()
        for other in ({"encoder": "same-width"}, {"query_prefix": "query: "}, {"schema": 2}):
            with patch.object(DA, "WRITTEN", (replace(DA.WRITTEN[0], **other),)):
                try:
                    DA.ensure_collection()
                except DA.WrongIndex as e:
                    assert "DOC_ENCODER" in str(e)
                else:
                    raise AssertionError(f"{other} was accepted")
            assert kept() == DA.WRITTEN[0].metadata and await t.snapshot() == before
    t.run(body)


def test_an_index_from_before_the_name_was_kept_gets_it():
    async def body():
        client, name = DA.get_qdrant(), DA.WRITTEN[0].collection
        info = client.get_collection(name)
        real, writes = client.get_collection, []
        info.config.metadata = None
        with patch.object(client, "get_collection", lambda n: info), \
             patch.object(client, "update_collection", lambda n, metadata: writes.append((n, metadata))):
            with patch.object(DA, "WRITTEN", (replace(DA.WRITTEN[0], encoder="other"),)):
                try:
                    DA.ensure_collection()
                except DA.WrongIndex:
                    pass
                else:
                    raise AssertionError("an old index was taken for one of the new encoder")
            assert not writes
            assert DA.ensure_collection() and writes == [(name, DA.WRITTEN[0].metadata)]
        assert client.get_collection == real
    t.run(body)


# --- the table and the backfill ------------------------------------------------------

def test_a_version_2_database_is_upgraded_and_keeps_its_data():
    async def body():
        async with chat_store.write_txn() as db:
            await db.execute("DROP TABLE documents")
        await (await chat_store.get_db()).execute("PRAGMA user_version = 2")
        await chat_store.close_db()
        await chat_store.init_db()
        assert (await t.rows("PRAGMA user_version"))[0]["user_version"] == 6
        assert len(await t.rows("SELECT * FROM messages")) == 1
        assert await t.snapshot() == EXPECTED
    t.run(body)


def test_everybody_sees_the_same_as_before_at_every_step_of_the_backfill():
    async def body():
        assert await t.snapshot() == EXPECTED, "before the backfill"
        real, left = chat_store.write_txn, 0

        def limited():
            nonlocal left
            if left == 0:
                raise RuntimeError("the service was stopped")
            left -= 1
            return real()

        for run in range(20):
            left = 1        # one batch, then an interruption
            with patch.object(DA, "BACKFILL_BATCH", 2), patch.object(chat_store, "write_txn", limited):
                try:
                    await DA.backfill()
                    break
                except RuntimeError:
                    pass
            assert len(await t.rows()) == 2 * (run + 1)
            assert await t.snapshot() == EXPECTED, f"after {run + 1} batches"
        assert run >= 3
        rows = await t.rows()
        assert {r["id"]: r["user_email"] for r in rows} == {doc(n): u for n, u in t.RECORDED_OWNER.items()}
        assert await t.snapshot() == EXPECTED, "after the backfill"
        assert await DA.backfill() == {"held_by_several": 2, "owner_unknown": 1}
        assert await t.rows() == rows and await t.snapshot() == EXPECTED, "after a second one"
    t.run(body)


def test_nobody_ever_sees_a_document_of_somebody_else():
    owners = {**t.RECORDED_OWNER, 9: CARA, 10: GHOST}
    for user in USERS:
        seen = {d["document_id"] for d in EXPECTED[user]["list"]["all"]}
        seen |= {h["document_id"] for a in EXPECTED[user]["search"].values() for h in a["results"]}
        seen |= {"d" + i for i, path in EXPECTED[user]["open"].items() if path}
        assert seen, user
        for i in seen - {doc(11), doc(12)}:
            assert owners[int(i[4:], 16)] == user, (user, i)


def test_what_a_record_says():
    async def body():
        await DA.backfill()
        rows = {r["id"]: r for r in await t.rows()}
        assert rows[doc(1)] == {"id": doc(1), "user_email": ANN, "filename": "ann-paper.txt",
                                "conversation_id": "c-ann", "project_id": "p-ann", "deleted_at": None, "collection_id": None,
                                "created_at": "2026-10-01T00:00:00Z", "updated_at": "2026-10-01T00:00:00Z"}
        assert rows[doc(2)]["created_at"] == "2023-11-14T22:13:22Z", "the file's own time"
        assert rows[doc(5)]["project_id"] is None, "that project is gone"
        assert (rows[doc(8)]["user_email"], rows[doc(8)]["project_id"]) == (BEN, None), "a project of another user"
        return list(rows.values())
    # Equal on two hosts, or a merge from a standby would see a conflict.
    assert t.run(body) == t.run(body)


def test_no_index_and_a_missing_mount_change_nothing():
    async def body():
        with patch.object(DA, "get_qdrant", lambda: None):
            assert await DA.backfill() == {} and await t.rows() == []
            assert (await DA.file_path(ANN, doc(2)) or "").endswith("ann-gel.png")
        await DA.backfill()
        rows = await t.rows()
        shutil.move(DA.USER_DOCS_DIR, DA.USER_DOCS_DIR + ".away")
        await DA.backfill()
        assert await t.rows() == rows
        shutil.move(DA.USER_DOCS_DIR + ".away", DA.USER_DOCS_DIR)
        assert await t.snapshot() == EXPECTED
    t.run(body)


def test_an_owner_written_just_before_a_key_move_is_corrected():
    async def body():
        await DA.backfill()
        rows = await t.rows()
        async with chat_store.write_txn() as db:
            await db.execute("UPDATE documents SET user_email = 'old@example.org' WHERE id = ?", (doc(1),))
        assert (await DA.backfill())["owner_corrected"] == 1
        assert await t.rows() == rows
    t.run(body)


def test_after_a_rollback():
    """Older code adds and deletes documents without looking at the table."""
    async def body():
        await DA.backfill()
        shutil.rmtree(t.stored(ANN, doc(1)))
        DA._delete_points(ANN, doc(1))
        os.makedirs(t.stored(ANN, doc(99)))
        Path(t.stored(ANN, doc(99)), "new.csv").write_text("a")
        for _ in range(2):
            listed = [d["document_id"] for d in await DS.list_documents(ANN)]
            assert doc(1) not in listed and doc(99) in listed
            assert await DA.file_path(ANN, doc(1)) is None
            assert await DA.model_status(ANN, [doc(1), doc(99)]) == {doc(1): "missing", doc(99): "ok"}
            await DA.backfill()
        assert [r["user_email"] for r in await t.rows() if r["id"] == doc(99)] == [ANN]
    t.run(body)


# --- every path, for the owner and for others -------------------------------------------

async def _opens(user, i) -> dict:
    """Every way to a stored document. False or None each time: no way in."""
    import vision
    from chat_service import _resolve_user_content_images
    from mcp.context import current_user_email
    from mcp.tools import documents
    source = importlib.import_module("mcp.tools.source")     # the package exports the function
    token = current_user_email.set(user)
    try:
        async def attach(block):
            try:
                await _resolve_user_content_images(content=[block], user_email=user,
                                                   conversation_id="", ephemeral=True)
                return True
            except vision.VisionError:
                return False
        followup = await vision.build_view_attachment_followup(
            [{"name": "view_attachment", "result": {"document_id": i, "filename": "x.png"}}], user)
        read = await source._fetch_user_document(i, source.AgentTrace("source"))
        return {
            "read": await DA.may_read(user, i), "manage": await DA.may_manage(user, i),
            "file": await DA.file_path(user, i), "model": await DA.model_path(user, i),
            "status": (await DA.model_status(user, [i])).get(i, "missing") != "missing",
            "attach": await attach({"type": "document", "document_id": i, "filename": "x"}),
            "attach image": await attach({"type": "image_url", "image_url": {"url": f"document:{i}"}}),
            "view": "error" not in await documents.view_attachment(i), "image again": followup,
            "source": read["outcome"] != "unresolved",
            "list": i in [d["document_id"] for d in await DS.list_documents(user)],
            "search": i in [h["document_id"] for h in (await DS.search_user_docs(t.QUERY, user, top_k=10))["results"]],
            "count": DA.count_points(user, i),
        }
    finally:
        current_user_email.reset(token)


def test_every_path_is_open_to_the_owner_only():
    async def body():
        outside = f"../{os.path.basename(os.path.dirname(t.stored(ANN, 'x')))}/{doc(1)}"
        for filled in (False, True):
            if filled:
                await DA.backfill()
            text, image = await _opens(ANN, doc(1)), await _opens(ANN, doc(2))
            assert not [k for k in text if not text[k] and not image[k]], (text, image)
            for user in (BEN, CARA, GHOST, "", None):
                for i in (doc(1), doc(2), doc(3)):
                    got = await _opens(user, i) if user else {
                        "read": await DA.may_read(user, i), "file": await DA.file_path(user, i),
                        "model": await DA.model_path(user, i)}
                    assert not any(got.values()), (filled, user, i, got)
            for i in ("doc_ffffffffffff", "..", ".", outside, "", "doc_00000000000G"):
                assert not any((await _opens(BEN, i)).values()), i
                assert await DA.delete(BEN, i) is False
        for i in (None, 5, ["x"]):
            assert not await DA.may_read(ANN, i) and await DA.model_path(ANN, i) is None
            assert await DA.delete(ANN, i) is False
        assert await t.snapshot() == EXPECTED
    t.run(body)


def test_the_account_key_is_compared_as_the_folder_name_is():
    async def body():
        await DA.backfill()
        assert await DA.may_read(CARA, doc(9)) and await DA.may_read(CARA.lower(), doc(9))
    t.run(body)


# --- upload and delete ------------------------------------------------------------------

def test_upload_writes_a_record_first():
    async def body():
        up = await DS.upload_document("new.txt", b"brand new zebra", ANN, "c-ann", "p-ann")
        [row] = await t.rows("SELECT * FROM documents WHERE id = ?", up["document_id"])
        assert (row["user_email"], row["filename"], row["conversation_id"], row["project_id"]) == (
            ANN, "new.txt", "c-ann", "p-ann")
        assert await DS.count_project_documents(ANN, "p-ann") == 2
        assert (await _opens(ANN, up["document_id"]))["source"]
        assert not any((await _opens(BEN, up["document_id"])).values())
        before = sorted(os.listdir(os.path.dirname(t.stored(ANN, "x"))))
        with patch.object(chat_store, "write_txn", side_effect=OSError("disk full")):
            try:
                await DS.upload_document("lost.txt", b"zebra", ANN)
                raise AssertionError("an upload without a record")
            except OSError:
                pass
        assert sorted(os.listdir(os.path.dirname(t.stored(ANN, "x")))) == before

        await DA.unfile_project(ANN, "p-ann")
        assert await DS.count_project_documents(ANN, "p-ann") == 0
        assert not [r for r in await t.rows() if r["project_id"]]
        assert t.points_of(doc(8))[0]["project_id"] == "p-ann", "another user's point is left alone"
    t.run(body)


def test_delete():
    async def body():
        for filled in (False, True):
            if filled:
                await DA.backfill()
            for n in ((1, 2) if not filled else (3, 5)):
                assert await DA.delete(BEN, doc(n)) is False
                assert await DA.may_read(ANN, doc(n))
                assert await DA.delete(ANN, doc(n)) is True
                assert not any((await _opens(ANN, doc(n))).values())
                assert await DA.delete(ANN, doc(n)) is True, "again: still a success"
                assert await DA.delete(BEN, doc(n)) is False
                assert not os.path.exists(t.stored(ANN, doc(n))) and not t.points_of(doc(n))
                [row] = await t.rows("SELECT * FROM documents WHERE id = ?", doc(n))
                assert row["deleted_at"] and (row["filename"], row["conversation_id"], row["project_id"]) == (
                    "", None, None)
        await DA.backfill()
        assert not {doc(n) for n in (1, 2, 3, 5)} & {d["document_id"] for d in await DS.list_documents(ANN)}
        after = await t.snapshot()
        assert all(after[u] == EXPECTED[u] for u in (BEN, CARA, GHOST))
    t.run(body)


def test_delete_of_an_id_that_two_users_hold_leaves_the_other_one():
    async def body():
        assert await DA.delete(ANN, doc(12)) is True
        assert await DA.delete(ANN, doc(11)) is True
        assert await DA.file_path(ANN, doc(12)) is None and await DA.file_path(BEN, doc(12))
        assert (await t.snapshot())[BEN] == EXPECTED[BEN]
    t.run(body)


def test_a_deletion_that_failed_halfway_is_hidden_and_finished_later():
    async def body():
        await DA.backfill()
        with patch.object(DA.shutil, "rmtree", side_effect=OSError("busy")):
            assert await DA.delete(ANN, doc(1)) is True
        with patch.object(DA, "_delete_points", side_effect=OSError("index down")):
            assert await DA.delete(ANN, doc(5)) is True
        assert os.path.exists(t.stored(ANN, doc(1))) and t.points_of(doc(5))
        for n in (1, 5):
            assert not any(v for k, v in (await _opens(ANN, doc(n))).items() if k != "count")
        assert (await DA.backfill())["deletions_finished"] == 2
        assert not os.path.exists(t.stored(ANN, doc(1))) and not t.points_of(doc(5))
    t.run(body)


def test_the_delete_route_says_404_for_a_document_the_caller_never_had():
    os.environ.setdefault("MUNIN_GATEWAY_TOKEN", "")
    import httpx
    import main

    async def body():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
            with patch.object(main, "_require_user_email", lambda request: ANN):
                got = [(await c.delete(f"/api/documents/{i}")).status_code
                       for i in (doc(6), "doc_ffffffffffff", doc(1), doc(1))]
        assert got == [404, 404, 200, 200] and await DA.may_read(BEN, doc(6))
    t.run(body)


# --- races, forced with events ------------------------------------------------------------

class Pause:
    """Stops a function that runs in a thread after its work, until released."""

    def __init__(self, func, before=False):
        self.func, self.before = func, before
        self.reached, self.go = threading.Event(), threading.Event()

    def __call__(self, *a, **k):
        out = None if self.before else self.func(*a, **k)
        self.reached.set()
        assert self.go.wait(20)
        return self.func(*a, **k) if self.before else out

    async def wait(self):
        assert await asyncio.to_thread(self.reached.wait, 20)


def test_delete_and_upload_while_the_backfill_holds_an_older_list():
    async def body():
        up = {}

        async def meanwhile():
            assert await DA.delete(ANN, doc(1)) and await DA.delete(ANN, doc(2))
            up.update(await DS.upload_document("new.txt", b"zebra", BEN, "c-ben"))

        # Once after it read the folders, once after it also read the records.
        pause = Pause(DA._survey_folders)
        with patch.object(DA, "_survey_folders", pause):
            task = DA.start_backfill()
            await pause.wait()
            await meanwhile()
            pause.go.set()
            await task
        await _check(up)
        async with chat_store.write_txn() as db:
            await db.execute("DELETE FROM documents")
        for n in (1, 2):
            os.makedirs(t.stored(ANN, doc(n)))
            Path(t.stored(ANN, doc(n)), "again.txt").write_text("zebra")
        real = chat_store.write_txn

        @asynccontextmanager
        async def late():
            with patch.object(chat_store, "write_txn", real):
                await meanwhile()
            async with real() as db:
                yield db
        with patch.object(chat_store, "write_txn", late):
            await DA.backfill()
        await _check(up)

    async def _check(up):
        rows = {r["id"]: r for r in await t.rows()}
        assert rows[doc(1)]["deleted_at"] and rows[doc(2)]["deleted_at"]
        assert not {doc(1), doc(2)} & {d["document_id"] for d in await DS.list_documents(ANN)}
        assert rows[up["document_id"]]["conversation_id"] == "c-ben"
    t.run(body)


def test_delete_while_the_document_is_embedded():
    async def body():
        encoder = t.Encoder()
        pause = Pause(encoder.encode, before=True)
        encoder.encode = pause
        with patch.object(DS, "get_doc_encoder", lambda name: encoder):
            task = asyncio.create_task(DS.upload_document("late.txt", b"late zebra", ANN))
            await pause.wait()
            [row] = [r for r in await t.rows() if r["filename"] == "late.txt"]
            assert await DA.delete(ANN, row["id"])
            pause.go.set()
            await task
        assert not t.points_of(row["id"])
    t.run(body)


def test_delete_while_ocr_runs():
    async def body():
        Path(t.stored(ANN, doc(4)), "ann-scan.pdf").write_bytes(pdf("q 595 0 0 842 0 0 cm /Im Do Q"))

        def ocr(raw, pages, seconds):
            Path(DA.ocr_cache_path(raw, "eng.2", 1)).write_bytes(b"readable copy")
            return ""
        pause = Pause(ocr)
        with patch.object(DS, "ocr_pdf", pause), patch.object(DS, "made_with", lambda: "eng.2"), \
                patch.object(DS, "ocr_available", lambda: True):
            task = asyncio.create_task(DS.ocr_and_embed(doc(4), ANN))
            await pause.wait()
            assert await DA.delete(ANN, doc(4))
            pause.go.set()
            await task
        assert not t.points_of(doc(4)) and not os.listdir(DA.OCR_CACHE_DIR)
    t.run(body)


def test_an_unreadable_database_is_an_error_and_not_a_guess():
    async def body():
        with patch.object(chat_store, "get_db", side_effect=OSError("gone")):
            for call in (DA.may_read(ANN, doc(1)), DA.model_path(ANN, doc(1)), DS.list_documents(ANN)):
                try:
                    await call
                    raise AssertionError("answered without the records")
                except OSError:
                    pass
    t.run(body)


# --- no module goes around it ---------------------------------------------------------------

UNASKED = "file_path|scan_folder|query_points|scroll_points|count_points|add_points|load_parsed|save_parsed|parsed_headers"
RULES = {
    "the collection's name": re.compile(r"""["']user_docs(_granite\w*)?["']|WRITTEN\[\d\]\.collection"""),
    "the folder": re.compile(r"USER_DOCS_DIR|/user_docs(_parsed)?\b|(document_access|\bDA)\.PARSED_DIR|USER_DOCS_PARSED_DIR"),
    "the folder's name": re.compile(r"user_hash\(|_email_hash|sha256\((owner|user|e?mail)"),
    "a private part of document_access": re.compile(r"(document_access|\bDA)\._"),
    "a path or index call without the model's right": re.compile(rf"document_access\.({UNASKED})\b"),
    # Under another name the two rules above would not see it.
    "document_access under another name": re.compile(
        r"import document_access +as\b|from document_access import [^\n]*(\*|\b_|\bas\b)|= *document_access *$", re.M),
    "a path or index call imported by name": re.compile(
        rf"from document_access import (\([^)]*|[^\n]*)\b({UNASKED}|_\w+)\b"),
    "the documents table": re.compile(r"\b(FROM|INTO|UPDATE|JOIN)\s+documents\b"),
}
# Who may, and why.
EXCEPTIONS = {
    "backend/retrieval/document_access.py": "it is the module",
    "backend/retrieval/doc_index.py": "describes the indexes",
    "backend/scripts/maintenance/reindex_user_docs.py": "compares and fills the indexes of all users",
    "backend/scripts/maintenance/merge_state.py": "merges two whole stores",
    "backend/scripts/maintenance/converge_emails.py": "renames the folders and keys of moved accounts",
    "backend/scripts/maintenance/fetch_lite_state.sh": "copies a whole store",
    "backend/scripts/maintenance/backfill_user_docs.py": "looks for unindexed files of all users",
    "backend/scripts/maintenance/reparse_user_docs.py": "parses the files of all users again",
    "backend/scripts/maintenance/reread_scans.py": "reads the scans of all users again",
    "backend/review/munin_review/act.py": "runs outside the service and asks it first",
    "backend/benchmarks/munin_bench/docsearch/run.py": "builds its own temporary store",
    "backend/benchmarks/munin_bench/docsearch/arms.py": "switches the search of that temporary store",
    "backend/benchmarks/munin_bench/docsearch/server_check.py": "copies that store to its own throwaway server",
}
# Extracts, indexes and lists for the user; everybody else goes through it or model_path.
PARTLY = {"backend/retrieval/document_store.py": "a path or index call without the model's right",
          # Hands the file to a person's browser, never to a model.
          "backend/retrieval/collection_routes.py": "a path or index call without the model's right"}


def _violations(name: str, text: str) -> list[str]:
    if name in EXCEPTIONS:
        return []
    return [f"{name}: {what}: {hit.group(0)}" for what, rule in RULES.items() if PARTLY.get(name) != what
            for hit in rule.finditer(text)]


def test_only_document_access_builds_a_path_or_asks_the_index():
    found, read = [], set()
    for folder in ("backend/retrieval", "backend/review", "backend/scripts", "backend/benchmarks/munin_bench"):
        for path in sorted((REPO / folder).rglob("*")):
            name = path.relative_to(REPO).as_posix()
            if path.suffix in (".py", ".sh") and "/tests/" not in name and "/node_modules/" not in name:
                read.add(name)
                found += _violations(name, path.read_text("utf-8", errors="replace"))
    assert not found, "\n".join(found)
    assert set(EXCEPTIONS) | set(PARTLY) <= read, "an exception names a file that is gone"
    for planted in ('qdrant.scroll(collection_name="user_docs")', "os.path.join(document_access.USER_DOCS_DIR, h)",
                    "folder = document_access.user_hash(user)", "hashlib.sha256(user_email.encode())",
                    "document_access._stored_file(user, i)", "await document_access.file_path(user, i)",
                    "from document_access import file_path", "from document_access import may_read, scan_folder",
                    "from document_access import (\n    WITHHELD,\n    scroll_points,\n)",
                    "document_access.load_parsed(path)", "document_access.parsed_headers(user)",
                    "os.listdir(document_access.PARSED_DIR)", "open('/data/user_docs_parsed/x')",
                    "from document_access import _rows", "from document_access import *",
                    "import document_access as access", "da = document_access",
                    'db.execute("SELECT * FROM documents")',
                    'db.execute("UPDATE documents SET user_email = ?")', 'db.execute("DELETE FROM documents")',
                    'db.execute("INSERT OR REPLACE INTO documents (id) VALUES (?)")'):
        assert _violations("backend/retrieval/mcp/tools/new.py", planted), planted
    for fine in ("from document_access import WITHHELD", "import document_access",
                 "path = await document_access.model_path(user, i)"):
        assert not _violations("backend/retrieval/mcp/tools/new.py", fine), fine


if __name__ == "__main__":
    sys.exit(t.main(globals()))
