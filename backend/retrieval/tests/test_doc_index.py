"""Two indexes at once: what is written where, what a failure or a deletion in
between leaves behind, and the script that puts it right."""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import document_testing as t  # noqa: E402
from document_testing import ANN, BEN, DA, DS, doc  # noqa: E402

import doc_chunks  # noqa: E402
import doc_index  # noqa: E402
import docparse  # noqa: E402
from qdrant_client.http import models as qm  # noqa: E402

OLD, NEW = doc_index.INDEXES["bge-base"], doc_index.INDEXES["granite-107m"]
SCRIPTS = HERE.parents[1] / "scripts"


def run(body, *indexes, **kw):
    with patch.object(DA, "WRITTEN", indexes or (OLD, NEW)):
        return t.run(body, **kw)


def points(index, doc_id=None) -> list[dict]:
    return [p for p in DA.scroll_points(index=index) if doc_id in (None, p["document_id"])]


def script(name):
    path = SCRIPTS / name
    if not path.is_file():
        print("[SKIP] the scripts are not next to this checkout")
        return None
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Broken:
    """The index, but every call named in ``calls`` fails for one collection."""

    def __init__(self, client, collection, *calls):
        self.client, self.collection, self.calls = client, collection, calls

    def __getattr__(self, name):
        real = getattr(self.client, name)

        def call(*args, **kw):
            if name in self.calls and self.collection in (kw.get("collection_name"), *args):
                raise ConnectionError("index down")
            return real(*args, **kw)
        return call


def broken(collection, *calls):
    client = DA.get_qdrant()
    return patch.object(DA, "get_qdrant", lambda: Broken(client, collection, *calls))


# --- settings ---------------------------------------------------------------------------------

def refused(call, *args) -> str:
    try:
        call(*args)
    except RuntimeError as e:
        return str(e)
    raise AssertionError("not refused")


def test_the_settings():
    chosen = doc_index.chosen
    assert chosen({}) == chosen({"DOC_ENCODER": "", "DOC_ENCODER_SECOND": ""}) == (OLD,)
    assert chosen({"DOC_ENCODER": "granite-107m", "DOC_ENCODER_SECOND": "bge-base"}) == (NEW, OLD)
    assert "is not one of" in refused(chosen, {"DOC_ENCODER": "granite"})
    assert "is not one of" in refused(chosen, {"DOC_ENCODER_SECOND": "granite"})
    assert "already" in refused(chosen, {"DOC_ENCODER_SECOND": "bge-base"})
    assert OLD.metadata == {"encoder": "bge-base", "query_prefix": "", "schema": 1}, "as it is stored today"


def test_by_default_only_the_first_index_is_made_and_nothing_is_added_to_it():
    async def body():
        up = await DS.upload_document("a.txt", b"zebra stripes", ANN)
        assert [c.name for c in DA.get_qdrant().get_collections().collections] == ["user_docs"]
        [p] = points(OLD, up["document_id"])
        assert list(p) == ["user_email", "conversation_id", "project_id", "document_id", "filename",
                           "chunk_index", "chunk_text", "total_chunks", "upload_time"]
    t.run(body)


def test_another_kind_of_index_is_refused():
    async def body():
        assert DA.ensure_collection()
        DA.get_qdrant().update_collection(NEW.collection, metadata={"chunk_tokens": 512})
        assert "granite-107m" in refused(DA.ensure_collection)
    run(body, store=False)


def test_a_model_that_is_missing_or_changed():
    with tempfile.TemporaryDirectory() as tmp:
        said = refused(doc_index.check_model, "granite-107m", tmp)
        assert "stage_doc_model.py" in said and tmp in said


# --- passages ---------------------------------------------------------------------------------

def test_a_passage_knows_its_place():
    B = docparse.Block
    parsed = docparse.Parsed("ok", [
        B("Buffers", "heading", page=1), B("one two three.\n\nfour five\r\nsix", heading="Buffers", page=1),
        B("name\tamount\nTris\t5\nNaCl\t7", "table", heading="Buffers", page=2), B("the end", page=3)])
    text = parsed.text()
    for limit in (12, 7, 60):
        passages = doc_chunks.split(parsed, t.words, limit)
        assert all(len(t.words(p.text, add_special_tokens=True)["offset_mapping"]) <= limit for p in passages)
        assert passages[0].place["start"] == 0 and passages[-1].place["end"] == len(text)
        for p in passages:
            assert text[p.place["start"]:p.place["end"]].split() == p.text.split()
        assert passages[0].place["heading"] == "Buffers" and passages[0].place["page"] == 1
        assert passages[-1].place["page_end"] == 3 and "sheet" not in passages[0].place
    assert len(doc_chunks.split(parsed, t.words, 60)) == 1
    assert doc_chunks.split(docparse.Parsed("ok"), t.words, 60) == []


def test_a_long_text_is_cut_in_windows_without_a_loss():
    lines = [f"line {n} of a long text" for n in range(300)]
    parsed = docparse.Parsed("ok", [docparse.Block("\n".join(lines))])
    with patch.object(doc_chunks, "WINDOW", 500):
        passages = doc_chunks.split(parsed, t.words, 40)
    assert {w for p in passages for w in p.text.split()} == set(parsed.text().split())
    assert all(parsed.text()[p.place["start"]:p.place["end"]] == p.text for p in passages)


def test_joined_passages_give_the_text_again():
    text = "\n\n".join(f"Paragraph {n} says something about sample {n * 7}." for n in range(80))
    assert doc_chunks.joined(DS.chunk_text(text)).split() == text.split()
    parsed = docparse.Parsed("ok", [docparse.Block(text)])
    assert doc_chunks.joined([p.text for p in doc_chunks.split(parsed, t.words, 40)]).split() == text.split()


# --- both indexes ----------------------------------------------------------------------------

def test_an_upload_goes_into_both_and_a_deletion_leaves_neither():
    async def body():
        up = await DS.upload_document("LP-2201 plan.txt", b"zebra stripes on LP-2201", ANN, "c-ann", "p-ann")
        i = up["document_id"]
        [old], [new] = points(OLD, i), points(NEW, i)
        assert {**old, **new} == {**new} and set(new) - set(old) == {"type", "parser", "start", "end"}
        assert new["type"] == "txt" and new["project_id"] == "p-ann"
        await DA.unfile_project(ANN, "p-ann")
        assert not points(OLD, i)[0].get("project_id") and not points(NEW, i)[0].get("project_id")
        assert await DA.delete(ANN, i)
        assert not points(OLD, i) and not points(NEW, i)
    run(body)


def test_an_index_that_is_not_configured_is_cleaned_too():
    async def body():
        i = (await DS.upload_document("a.txt", b"zebra", ANN))["document_id"]
        with patch.object(DA, "WRITTEN", (OLD,)):
            assert await DA.delete(ANN, i)
        assert not points(NEW, i)
    run(body)


def test_the_second_index_never_breaks_an_upload():
    async def body():
        with broken(NEW.collection, "upsert"):
            up = await DS.upload_document("a.txt", b"zebra", ANN)
        assert up["status"] == "embedded" and points(OLD, up["document_id"]) and not points(NEW, up["document_id"])
    run(body)


def test_a_second_index_of_the_wrong_kind_never_breaks_an_upload():
    async def body():
        DA.get_qdrant().update_collection(NEW.collection, metadata={"chunk_tokens": 512})
        up = await DS.upload_document("a.txt", b"zebra", ANN)
        assert up["status"] == "embedded" and points(OLD, up["document_id"]) and not points(NEW, up["document_id"])
    run(body)


def test_half_a_document_does_not_stay():
    async def body():
        text = "\n\n".join(f"paragraph {n} " + "word " * 60 for n in range(40))
        client, seen = DA.get_qdrant(), []

        class Second(Broken):
            def __getattr__(self, name):
                if name == "upsert":
                    seen.append(name)
                    if len(seen) == 3:
                        raise ConnectionError("index down")
                return getattr(client, name)
        with patch.object(DA, "UPSERT_POINTS", 2), patch.object(DA, "WRITTEN", (NEW, OLD)), \
                patch.object(DA, "get_qdrant", lambda: Second(client, "")):
            try:
                await DS.upload_document("long.txt", text.encode(), ANN)
                raise AssertionError("the first index may fail an upload")
            except ConnectionError:
                pass
        assert not points(NEW)
    run(body, store=False)


def test_deleted_or_moved_while_it_is_written():
    async def body():
        for index in (OLD, NEW):
            up = await DS.upload_document("a.txt", b"zebra", ANN, None, "p-ann")
            i, real = up["document_id"], DA._delete_from
            done = []

            def cut_in(collection, user, doc_id, keep=()):
                real(collection, user, doc_id, keep)
                if keep and not done:       # the points are in, the record not yet looked at again
                    done.append(1)
                    asyncio.run_coroutine_threadsafe(change(i), loop).result(10)
            loop = asyncio.get_running_loop()
            doc_ = await DS.parsed(await DA.file_path(ANN, i))
            for change, left in ((lambda i: DA.unfile_project(ANN, "p-ann"), 1), (lambda i: DA.delete(ANN, i), 0)):
                done.clear()
                with patch.object(DA, "_delete_from", cut_in):
                    await DS.index_document(doc_, ANN, i, "a.txt", "t", None, "p-ann", indexes=(index,))
                assert done and len(points(index, i)) == left
                assert not any(p.get("project_id") for p in points(index, i))
    run(body)


def test_a_deletion_that_one_index_misses_is_finished_at_the_next_start():
    async def body():
        for index in (OLD, NEW):
            await DA.backfill()
            i = (await DS.upload_document("a.txt", b"zebra", ANN))["document_id"]
            with broken(index.collection, "delete"):
                await DA.delete(ANN, i)
            other = NEW if index is OLD else OLD
            assert points(index, i) and not points(other, i), "the failure of one keeps the other from nothing"
            assert not (await DS.search_user_docs("zebra", ANN, top_k=50))["results"] or all(
                h["document_id"] != i for h in (await DS.search_user_docs("zebra", ANN, top_k=50))["results"])
            await DA.backfill()
            assert not points(index, i)
    run(body)


# --- search -----------------------------------------------------------------------------------

def test_search_finds_words_and_only_the_users_own():
    async def body():
        await DS.upload_document("LP-2201.txt", b"nothing in common", ANN)
        await DS.upload_document("LP-2201.txt", b"nothing in common either", BEN)
        found = await DS.search_user_docs("LP2201", ANN)
        assert found["results"][0]["filename"] == "LP-2201.txt" and "either" not in json.dumps(found)
    run(body, NEW, OLD, store=False)


def test_a_failed_search_is_not_an_empty_answer():
    async def body():
        with broken(OLD.collection, "query_points", "scroll"):
            found = await DS.search_user_docs("zebra", ANN)
            listed = await DS.list_documents(ANN)
        assert found["results"] == [] and found["error"] == DS.SEARCH_FAILED
        paper = next(d for d in listed if d["document_id"] == doc(1))
        assert paper["status"] == "stored"
        with patch.object(DA, "get_qdrant", lambda: None):
            assert (await DS.search_user_docs("zebra", ANN))["error"] == DS.SEARCH_FAILED
        assert "error" not in await DS.search_user_docs("", ANN)
    t.run(body)


def test_the_list_says_when_the_index_gives_no_answer():
    from mcp.context import current_user_email
    from mcp.tools import documents

    async def body():
        current_user_email.set(ANN)
        with broken(OLD.collection, "scroll"):
            told = await documents.list_documents()
            assert told["total"] and "NOT embedded" not in json.dumps(told) and "no answer" in told["note_index"]
            shutil.rmtree(DA.USER_DOCS_DIR)
            told = await documents.list_documents()
            assert told["total"] == 0 and "store is empty" not in json.dumps(told) and "no answer" in told["note_index"]
        assert "note_index" not in await documents.list_documents()
    t.run(body)


# --- the script ------------------------------------------------------------------------------

def test_reindexing():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def call(*args) -> tuple[int, str]:
        code, said = await reindex(tool, *args)
        assert not any(w in said for w in ("ann-", "ben-", "zebra", "u1", "u2")), said
        return code, said

    async def body():
        await DA.backfill()
        i = (await DS.upload_document("later.txt", b"both have it", ANN))["document_id"]
        before = points(OLD, i)
        code, said = await call("--check")
        assert code == 1 and f"{doc(1)} {NEW.collection}: missing" in said and i not in said
        code, said = await call("--dry-run")
        assert code == 0 and f"{doc(3)} {NEW.collection}: missing, from: old passages" in said
        assert [p["document_id"] for p in points(NEW)] == [i] and points(OLD, i) == before
        code, said = await call()
        assert code == 0 and "written" in said, said
        # A document of which only the points are left keeps its text, and both indexes agree
        # about whose it is, on the chat and on the project.
        assert "without a file" in points(NEW, doc(3))[0]["chunk_text"]
        for n in (1, 3, 5, 6, 8, 9, 11, 12):
            keys = lambda index: {(p["user_email"], p.get("conversation_id"), p.get("project_id"))  # noqa: E731
                                  for p in points(index, doc(n))}
            assert keys(OLD) == keys(NEW) and keys(NEW), n
        assert (await call("--check"))[0] == 0
        held = points(NEW)
        code, said = await call()
        assert "in place." in said and "Done:" not in said and points(NEW) == held

        # What it finds and repairs: one passage gone, one in the wrong project, one left over.
        DA._delete_from(NEW.collection, ANN, doc(1))
        DA._file_points(NEW.collection, DA.search_filter(BEN, document_id=doc(6)), "p-x")
        with broken(NEW.collection, "delete"):
            await DA.delete(ANN, i)
        code, said = await call("--check")
        assert code == 1 and all(w in said for w in (": missing", ": other project", f"{i} left over"))
        with broken(NEW.collection, "delete"):      # one that is left over does not stop the others
            code, said = await call()
        assert code == 1 and "failed, run this again" in said and points(NEW, doc(1)), said
        DA._delete_from(NEW.collection, ANN, doc(1))
        with broken(NEW.collection, "upsert"):
            code, said = await call()
        assert code == 1 and "failed, run this again" in said
        assert (await call())[0] == 0 and (await call("--check"))[0] == 0
        assert points(NEW, doc(1)) and not points(NEW, i)
    run(body)


async def reindex(tool, *args) -> tuple[int, str]:
    out = io.StringIO()
    with patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(out), \
            patch.object(tool.chat_store, "close_db", lambda: asyncio.sleep(0)):
        return await tool.main(), out.getvalue()


LONG = "\n\n".join(f"Item{n:03d} " + "word " * 60 for n in range(60))


def items(index, doc_id) -> set:
    return {w for p in points(index, doc_id) for w in p["chunk_text"].split() if w.startswith("Item")}


async def only_points(text=LONG) -> str:
    """A document of ANN of which only the points in the old index are left."""
    with patch.object(DA, "WRITTEN", (OLD,)):
        i = (await DS.upload_document("lost.txt", text.encode(), ANN, "c-ann"))["document_id"]
    shutil.rmtree(DA._doc_dir(ANN, i))
    DA._sweep_parsed()
    return i


def one_twice(i):
    client = DA.get_qdrant()
    [p] = client.retrieve(OLD.collection, [DA.point_id(ANN, i, 0)], with_vectors=True)
    client.upsert(OLD.collection, [qm.PointStruct(id=str(uuid.uuid4()), vector=p.vector, payload=p.payload)])


def one_missing(i):
    DA.get_qdrant().delete(OLD.collection, qm.PointIdsList(points=[DA.point_id(ANN, i, 1)]))


def test_a_failed_write_never_costs_the_last_copy():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        for damage in (one_twice, one_missing):
            i = await only_points()
            damage(i)
            before = items(OLD, i)
            for index in (OLD, NEW):
                with broken(index.collection, "upsert"):
                    await reindex(tool)
                assert items(OLD, i) == before, (damage.__name__, index.collection)
            await reindex(tool)
            assert items(NEW, i) == items(OLD, i) == before
            for _ in range(2):      # what is lost stays visible, however often this runs
                code, said = await reindex(tool, "--check")
                assert (code, i in said) == ((0, False) if damage is one_twice else (1, True)), said
                await reindex(tool)
            await DA.delete(ANN, i)
    run(body)


def test_a_failed_rewrite_leaves_the_document_searchable():
    async def body():
        i = (await DS.upload_document("a.txt", LONG.encode(), ANN))["document_id"]
        doc_ = await DS.parsed(await DA.file_path(ANN, i))
        with broken(OLD.collection, "upsert"):
            try:
                await DS.index_document(doc_, ANN, i, "a.txt", "t")
                raise AssertionError("not failed")
            except ConnectionError:
                pass
        assert items(OLD, i) == set(LONG.split()) - {"word"}
    run(body)


class Killed(BaseException):
    pass


@contextlib.contextmanager
def killed_at_the_second_batch(index):
    client, seen = DA.get_qdrant(), []

    class Client(Broken):
        def __getattr__(self, name):
            real = getattr(client, name)

            def upsert(collection_name, points):
                seen.append(collection_name)
                if seen.count(index.collection) == 2:
                    raise Killed()
                return real(collection_name=collection_name, points=points)
            return upsert if name == "upsert" else real
    try:
        with patch.object(DA, "UPSERT_POINTS", 14), patch.object(DA, "get_qdrant", lambda: Client(client, "")):
            yield
        raise AssertionError("not killed")
    except Killed:
        pass


def test_an_interrupted_copy_is_not_taken_for_the_document():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        await reindex(tool)
        i = await only_points()
        with killed_at_the_second_batch(NEW):
            await reindex(tool)
        assert len(points(NEW, i)) > len(points(OLD, i)) and len(items(NEW, i)) < 60, "more passages, less text"
        code, said = await reindex(tool)
        assert code == 0 and items(NEW, i) == items(OLD, i) and len(items(NEW, i)) == 60, said
        assert (await reindex(tool, "--check"))[0] == 0
        # The same when the only source has a gap itself.
        i = await only_points()
        one_missing(i)
        with killed_at_the_second_batch(NEW):
            await reindex(tool)
        await reindex(tool)
        assert items(NEW, i) == items(OLD, i) and (await reindex(tool, "--check"))[0] == 1
    run(body)


def test_the_check_sees_two_texts_and_another_chat():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        i = (await DS.upload_document("a.txt", LONG.encode(), ANN, "c-ann"))["document_id"]
        await reindex(tool)
        path = await DA.file_path(ANN, i)
        newer = await DS.parsed(path)
        newer = docparse.Parsed("ok", [docparse.Block(LONG.replace("Item", "Next"))], parser=newer.parser + 1)
        with patch.object(docparse, "PARSER", newer.parser):
            DA.save_parsed(path, newer)
            with killed_at_the_second_batch(NEW):
                await reindex(tool)
            code, said = await reindex(tool, "--check")
            assert code == 1 and i in said, said
            await reindex(tool)
            assert not items(NEW, i) and (await reindex(tool, "--check"))[0] == 0
            DA.get_qdrant().set_payload(NEW.collection, {"conversation_id": "c-x"}, DA.search_filter(ANN, document_id=i))
            code, said = await reindex(tool, "--check")
            assert code == 1 and "other chat" in said, said
            await reindex(tool)
            assert {p["conversation_id"] for p in points(NEW, i)} == {"c-ann"}
    run(body)


def test_a_deletion_without_a_mark_is_not_undone():
    """Two users hold the id, so there is no record. The index that is searched says whether
    the document is there, as it does for the user."""
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        await reindex(tool)
        with broken(NEW.collection, "delete"):
            assert await DA.delete(ANN, doc(12))
        anns = lambda index: [p for p in points(index, doc(12)) if p["user_email"] == ANN]  # noqa: E731
        assert anns(NEW) and not anns(OLD)
        for args in ((), ("--check",)):
            code, said = await reindex(tool, *args)
            assert anns(NEW) and not anns(OLD) and doc(12) in said
        assert code == 1
    run(body)


def test_points_under_an_old_user_key_go():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        await reindex(tool)
        async def moved() -> str:
            i = (await DS.upload_document("a.txt", b"zebra", "u7"))["document_id"]
            # An older converge_emails.py: the new index keeps the old key.
            os.makedirs(DA._user_dir("u8"), exist_ok=True)
            os.rename(DA._doc_dir("u7", i), DA._doc_dir("u8", i))
            async with t.chat_store.write_txn() as db:
                await db.execute("UPDATE documents SET user_email = 'u8' WHERE id = ?", (i,))
            DA.get_qdrant().set_payload(OLD.collection, {"user_email": "u8"}, DA.search_filter("u7", document_id=i))
            return i
        i = await moved()
        assert (await reindex(tool, "--check"))[0] == 1
        await reindex(tool)
        assert (await reindex(tool, "--check"))[0] == 0
        assert {p["user_email"] for p in points(NEW, i)} == {"u8"}
        # Deleted before the script ran: the next start removes it under every key.
        i = await moved()
        await DA.delete("u8", i)
        await DA.backfill()
        assert not points(NEW, i)
    run(body)


def test_the_check_does_not_call_a_file_of_nobody_in_place():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        await reindex(tool)
        os.makedirs(DA._doc_dir("nobody", doc(99)))
        Path(DA._doc_dir("nobody", doc(99)), "x.txt").write_text("text")
        code, said = await reindex(tool, "--check")
        assert code == 0 and "Everything is in place." not in said and doc(99) in said, said
    run(body)


def test_a_document_deleted_during_reindexing_stays_deleted():
    tool = script("maintenance/reindex_user_docs.py")
    if not tool:
        return

    async def body():
        await DA.backfill()
        for user, n in ((ANN, 1), (ANN, 3), (ANN, 12)):     # with a record, without a file, without a record
            real = DS.index_document

            async def after_deletion(*args, **kw):
                assert await DA.delete(user, doc(n))
                return await real(*args, **kw)
            d = await tool.Document(user, doc(n)).look()
            assert (d.row is None) == (n == 12)
            with patch.object(DS, "index_document", after_deletion):
                await d.write({NEW: "missing"})
            for index in (OLD, NEW):
                assert not [p for p in points(index, doc(n)) if p["user_email"] == user], (n, index.collection)
        assert points(OLD, doc(12)), "the other user's document with this id"
    run(body)


def test_the_model_is_stored_in_32_bit():
    tool = script("stage_doc_model.py")
    if not tool:
        return
    with tempfile.TemporaryDirectory() as tmp:
        values = [1.5, -2.0, 0.0]
        data = b"".join(struct.pack("<f", v)[2:] for v in values)
        head = json.dumps({"__metadata__": {"format": "pt"},
                           "w": {"dtype": "BF16", "shape": [3], "data_offsets": [0, 6]}}).encode()
        a, b = Path(tmp, "a"), Path(tmp, "b")
        a.write_bytes(struct.pack("<Q", len(head)) + head + data)
        tool.to_32bit(a, b)
        raw = b.read_bytes()
        size = struct.unpack("<Q", raw[:8])[0]
        assert json.loads(raw[8:8 + size])["w"] == {"dtype": "F32", "shape": [3], "data_offsets": [0, 12]}
        assert size % 8 == 0 and list(struct.unpack("<3f", raw[8 + size:])) == values


if __name__ == "__main__":
    sys.exit(t.main(globals()))
