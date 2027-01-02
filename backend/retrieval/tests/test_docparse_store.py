"""Where the text of a document is kept, when it is parsed, that it goes with the
document, what the list and the prompt say, and that papers are read as before."""
import asyncio
import contextlib
import hashlib
import importlib
import importlib.util
import inspect
import io
import json
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import document_testing as t
import docparse_testing as d
from document_testing import ANN, BEN, DA, DS, chat_store, doc
from docparse_testing import docx, p, pdf, r, text

import doc_ocr  # noqa: E402
import docparse  # noqa: E402
from mcp.context import current_user_email  # noqa: E402

source = importlib.import_module("mcp.tools.source")     # the package exports the function
paper_reading = importlib.import_module("mcp.tools.paper_reading")
documents = importlib.import_module("mcp.tools.documents")

GOOD = pdf(text(72, 700, "The zebra enzyme was measured on Monday."))
SCAN = pdf("q 595 0 0 842 0 0 cm /Im Do Q")
HIDDEN = pdf(text(72, 700, "The zebra enzyme was measured.") + text(72, 600, "SECRETWORD", before="1 g"))


@contextlib.contextmanager
def counted():
    """The files that were really parsed."""
    real, seen = DS.docparse_run.parse, []

    async def parse(path, ext, *owner):
        seen.append(os.path.basename(path))
        return await real(path, ext, *owner)
    with patch.object(DS.docparse_run, "parse", parse):
        yield seen


def parsed_file(user: str, doc_id: str) -> Path:
    """Built here a second time on purpose."""
    return Path(DA.PARSED_DIR, hashlib.sha256(user.encode()).hexdigest()[:16], f"{doc_id}.parsed")


async def upload(name: str, data: bytes, user: str = ANN) -> dict:
    return await DS.upload_document(name, data, user)


# --- stored once, beside the document -----------------------------------------------------

def test_an_upload_is_parsed_once_and_kept_beside_the_document():
    async def body():
        with counted() as seen:
            up = await upload("a.pdf", GOOD)
            path = await DA.file_path(ANN, up["document_id"])
            for _ in range(3):
                assert (await DS.read_document(path)) == ("The zebra enzyme was measured on Monday.", "")
        assert seen == ["a.pdf"] and up["status"] == "embedded" and not {"reason", "note"} & set(up)
        kept = parsed_file(ANN, up["document_id"])
        assert os.listdir(os.path.dirname(path)) == ["a.pdf"], "the document's folder has one file"
        assert [f.name for f in kept.parent.iterdir()] == [kept.name]
        assert oct(kept.parent.stat().st_mode)[-3:] == oct(kept.parent.parent.stat().st_mode)[-3:] == "700"
        head = json.loads(kept.read_text().splitlines()[0])
        assert (head["format"], head["parser"], head["status"], head["pages"]) == (1, docparse.PARSER, "ok", 1)
        assert "a.pdf" not in kept.read_text()
    t.run(body, store=False)


def test_a_document_from_before_is_parsed_when_it_is_needed():
    async def body():
        path = await DA.file_path(ANN, doc(1))
        with counted() as seen:
            texts = await asyncio.gather(*(DS.read_document(path) for _ in range(10)))
            assert {x[0] for x in texts} == {"zebra enzyme kinetics measured by ann"} and len(seen) == 1
            await DS.read_document(path)
        assert len(seen) == 1 and parsed_file(ANN, doc(1)).is_file()
        # A caller that goes away does not take the result from the others.
        path = await DA.file_path(ANN, doc(5))
        first, second = (asyncio.create_task(DS.read_document(path)) for _ in range(2))
        await asyncio.sleep(0.01)
        first.cancel()
        assert (await second)[0] == "enzyme from a project that is gone"
        assert await DS.read_document(os.path.join(t.stored(ANN, doc(77)), "x.txt")) is None
    t.run(body)


def test_failures_are_kept_and_busy_is_not():
    async def body():
        with counted() as seen:
            up = await upload("bad.pdf", b"%PDF-1.4 nothing")
            assert (up["status"], up["reason"], "ocr_pending" in up) == ("stored", "damaged", False)
            path = await DA.file_path(ANN, up["document_id"])
            for _ in range(2):
                assert (await DS.read_document(path)) == ("", up["note"])
            assert len(seen) == 1
            with patch.object(docparse, "PARSER", 2):
                await DS.read_document(path)
            assert len(seen) == 2, "a new parser tries again"
        for status in docparse.NOT_STORED:
            async def no(path, ext, owner, status=status):
                return docparse.Parsed(status)
            with patch.object(DS.docparse_run, "parse", no):
                up = await upload("later.txt", b"zebra")
            assert up["reason"] == status and not parsed_file(ANN, up["document_id"]).exists()
            assert (await DS.read_document(await DA.file_path(ANN, up["document_id"])))[0] == "zebra"
        # Unusable content is the same as none.
        kept = parsed_file(ANN, up["document_id"])
        for junk in (b"", b"{", b'{"format": 9}\n', kept.read_bytes()[:-9]):
            kept.write_bytes(junk)
            assert (await DS.read_document(await DA.file_path(ANN, up["document_id"])))[0] == "zebra", junk
        # An older result with text is used as it is, and not replaced by a failure.
        old = docparse.Parsed("ok", [docparse.Block("older text")], parser=0)
        path = await DA.file_path(ANN, up["document_id"])
        DA.save_parsed(path, old)
        with counted() as seen:
            assert (await DS.read_document(path))[0] == "older text" and not seen

        async def fails(*_):
            return docparse.Parsed("limit")
        with patch.object(DS.docparse_run, "parse", fails):
            assert (await DS.parse_again(path)).text() == "older text"
        assert DA.load_parsed(path).parser == 0
    t.run(body, store=False)


def test_a_document_that_found_no_place_is_read_later():
    import main
    from fastapi import BackgroundTasks, UploadFile
    real, tries = DS.docparse_run.parse, []

    async def full(path, ext, *owner):
        tries.append(owner)
        return docparse.Parsed("busy") if len(tries) < 4 else await real(path, ext, *owner)

    async def body():
        with patch.object(DS.docparse_run, "parse", full):
            up = await upload("later.pdf", GOOD)
            assert (up["reason"], up["read_pending"]) == ("busy", True)
            assert (await DS.read_later(up["document_id"], ANN, "c1"))["read"] == "ok"
        assert len(tries) == 4 and all(o == tries[0] and o[0] for o in tries), "the user's own place"
        [point] = t.points_of(up["document_id"])
        assert (point["chunk_text"], point["conversation_id"]) == ("The zebra enzyme was measured on Monday.", "c1")
        [listed] = await DS.list_documents(ANN)
        assert listed["status"] == "embedded" and "reason" not in listed
        # The route starts it, and does not show the mark.
        tasks = BackgroundTasks()

        async def pending(**k):
            return {"document_id": "x", "read_pending": True}
        with patch.object(DS, "upload_document", pending), patch.object(main, "_require_user_email", lambda r: ANN):
            out = await main.api_upload_document(
                None, tasks, UploadFile(io.BytesIO(GOOD), filename="a.pdf"), None, None, None)
        assert "read_pending" not in out and [x.func for x in tasks.tasks] == [DS.read_later]
        # Deleted meanwhile.
        up = await upload("gone.txt", b"zebra")
        await DA.delete(ANN, up["document_id"])
        assert (await DS.read_later(up["document_id"], ANN))["read"] == "skipped"
    t.run(body, store=False)


def test_a_full_disk_does_not_stop_an_upload():
    async def body():
        with patch.object(DA.os, "replace", side_effect=OSError("disk full")):
            up = await upload("a.txt", b"zebra")
        assert up["status"] == "embedded" and not list(parsed_file(ANN, "x").parent.iterdir()), "no draft is left"
    t.run(body, store=False)


# --- gone with the document ------------------------------------------------------------------

def test_the_text_goes_with_the_document():
    async def body():
        ups = [await upload(f"{n}.txt", b"zebra") for n in range(3)]
        ids = [u["document_id"] for u in ups]
        kept = [parsed_file(ANN, i) for i in ids]
        assert all(k.is_file() for k in kept)
        assert await DA.delete(ANN, ids[0]) and not kept[0].exists() and kept[1].exists()

        # The text could not be removed: the next start does it.
        real = os.unlink

        def stuck(path, *a, **k):
            if str(path).endswith(".parsed"):
                raise OSError("busy")
            return real(path, *a, **k)
        with patch.object(DA.os, "unlink", stuck):
            assert await DA.delete(ANN, ids[1])
        assert kept[1].exists() and not os.path.exists(t.stored(ANN, ids[1]))
        # The folder could not be removed: the next start does all of it.
        with patch.object(DA.shutil, "rmtree", side_effect=OSError("busy")):
            assert await DA.delete(ANN, ids[2])
        await DS.parse_again(os.path.join(t.stored(ANN, ids[2]), "2.txt"))
        assert kept[2].exists(), "a parse that ended after the deletion"
        await DA.backfill()
        assert not kept[1].exists() and not kept[2].exists() and not os.path.exists(t.stored(ANN, ids[2]))
    t.run(body)


def test_a_deletion_during_the_parse():
    async def body():
        reached, go = asyncio.Event(), asyncio.Event()
        real = DS.docparse_run.parse

        async def slow(*args):
            out = await real(*args)
            reached.set()
            await go.wait()
            return out
        with patch.object(DS.docparse_run, "parse", slow):
            task = asyncio.create_task(upload("late.txt", b"late zebra"))
            await reached.wait()
            [row] = [r for r in await t.rows() if r["filename"] == "late.txt"]
            assert await DA.delete(ANN, row["id"])
            go.set()
            await task
        assert not parsed_file(ANN, row["id"]).exists() and not t.points_of(row["id"])
    t.run(body, store=False)


def test_the_start_removes_texts_without_a_document():
    async def body():
        up = await upload("a.txt", b"zebra")
        kept = parsed_file(ANN, up["document_id"])
        draft, stranger = kept.with_name("tmpold.tmp"), kept.with_name("notes.txt")
        for f in (draft, stranger):
            f.write_text("x")
        os.utime(draft, (1, 1))
        # converge_emails.py moves the folder of a document to another key.
        moved = Path(t.stored(BEN, up["document_id"]))
        moved.parent.mkdir(exist_ok=True)
        shutil.move(t.stored(ANN, up["document_id"]), moved)
        assert (await DA.backfill())["texts_removed"] == 2
        assert not kept.exists() and not draft.exists() and stranger.exists()
        assert (await DS.read_document(str(moved / "a.txt")))[0] == "zebra"
        assert parsed_file(BEN, up["document_id"]).exists()
        assert "texts_removed" not in await DA.backfill()
        # A missing mount is no reason to remove anything.
        shutil.move(DA.USER_DOCS_DIR, DA.USER_DOCS_DIR + ".away")
        assert await DA.backfill() == {} and parsed_file(BEN, up["document_id"]).exists()
    t.run(body)


def test_only_paths_of_stored_documents_are_taken():
    async def body():
        for path in ("/etc/passwd", os.path.join(DA.USER_DOCS_DIR, "x"), os.path.join(DA.USER_DOCS_DIR, "h", "..", "a", "b"),
                     os.path.join(DA.USER_DOCS_DIR, "h", "doc_zz", "f"), "/elsewhere/h/" + doc(1) + "/f"):
            assert DA.load_parsed(path) is None
            try:
                DA.save_parsed(path, docparse.Parsed("ok"))
            except ValueError:
                continue
            raise AssertionError(path)
        assert not os.path.exists(DA.PARSED_DIR)
    t.run(body, store=False)


def test_a_withheld_document_is_not_parsed():
    async def body():
        up = await upload("secret.txt", b"zebra")
        parsed_file(ANN, up["document_id"]).unlink()
        t.use_check()
        t.withhold_ext.WITHHELD.add(up["document_id"])
        token = current_user_email.set(ANN)
        try:
            from chat_service import _resolve_user_content_images
            with counted() as seen:
                got = await source._fetch_user_document(up["document_id"], source.AgentTrace("source"))
                blocks, _ = await _resolve_user_content_images(
                    content=[{"type": "document", "document_id": up["document_id"], "filename": "secret.txt"}],
                    user_email=ANN, conversation_id="", ephemeral=True)
        finally:
            current_user_email.reset(token)
        assert got["outcome"] == "withheld" and "zebra" not in str(blocks) and not seen
        assert not parsed_file(ANN, up["document_id"]).exists()
    t.run(body, store=False)


# --- OCR ---------------------------------------------------------------------------------------

def test_a_scan_shows_its_ocr_text_once_it_is_there():
    async def body():
        def ocr(raw, pages, seconds):
            assert pages == "1"
            Path(DA.ocr_cache_path(raw, "deu+eng.2", 1)).write_bytes(
                pdf("q 595 0 0 842 0 0 cm /Im Do Q " + text(72, 700, "zebra from the scan", before="3 Tr")))
            return ""
        with patch.object(doc_ocr, "installed", lambda: {"deu", "eng"}), patch.object(DS, "ocr_pdf", ocr):
            up = await upload("scan.pdf", SCAN)
            assert (up["reason"], up["ocr_pending"]) == ("no_text_layer", True)
            path = await DA.file_path(ANN, up["document_id"])
            DS._reading[up["document_id"]] = ANN       # as start_ocr does
            assert "OCR) is still running" in (await DS.read_document(path))[1]
            [listed] = await DS.list_documents(ANN)
            assert (listed["status"], listed["reason"]) == ("stored", "no_text_layer")
            assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
            assert (await DS.read_document(path)) == ("zebra from the scan", "")
            assert DA.load_parsed(path).meta["ocr"] is True
            [listed] = await DS.list_documents(ANN)
            assert listed["status"] == "embedded" and "reason" not in listed
            # The copy is found again, and without it the text stays.
            assert (await DS.parse_again(path)).text() == "zebra from the scan"
            os.unlink(DA.ocr_cache_path(SCAN, "deu+eng.2", 1))
            assert (await DS.parse_again(path)).text() == "zebra from the scan"
            assert DA.load_parsed(path).meta["ocr_by"] == "deu+eng.2"
    t.run(body, store=False)


# --- what is said about it ------------------------------------------------------------------------

def test_the_list_says_what_was_left_out_and_why():
    async def body():
        for name, data in (("good.pdf", GOOD), ("hidden.pdf", HIDDEN), ("bad.pdf", b"nothing"), ("empty.docx", docx(p(r("")))),
                           ("plate.h5", b"PK"), ("nmr.zip", b"PK"), ("gel.png", t.PNG)):
            up = await upload(name, data)
            if name == "hidden.pdf":
                assert up["hidden_text"] is True and up["note"].endswith("It was left out.") and "reason" not in up
        by = {x["filename"]: x for x in await DS.list_documents(ANN)}
        assert by["hidden.pdf"]["hidden_text"] is True and by["hidden.pdf"]["status"] == "embedded"
        assert by["bad.pdf"]["reason"] == "damaged" and "not a real PDF" in by["bad.pdf"]["note"]
        assert by["empty.docx"]["reason"] == "no_text_extracted"
        assert not {"reason", "note", "hidden_text"} & (set(by["good.pdf"]) | set(by["plate.h5"]) | set(by["gel.png"]))
        token = current_user_email.set(ANN)
        try:
            got = await documents.list_documents()
            found = await documents.search_user_docs("zebra SECRETWORD enzyme")
        finally:
            current_user_email.reset(token)
        note = got["note_unsearchable"]
        assert note.startswith("2 text document(s)") and "bad.pdf: The file is damaged" in note
        assert "2 of these are data files, stored for code (nmr.zip, plate.h5)" in note
        assert "1 of these are images" in note and "extraction failed" not in note.lower()
        assert got["note_hidden"].startswith("1 of these") and "hidden.pdf" in got["note_hidden"]
        assert "SECRETWORD" not in json.dumps([got, found, t.points_of(by["hidden.pdf"]["document_id"])])
    t.run(body, store=False)


def test_a_data_file_is_not_a_failed_text():
    async def body():
        up = await upload("nmr.zip", b"PK")
        with counted() as seen:
            text, about = await DS.read_document(await DA.file_path(ANN, up["document_id"]))
        assert (text, about) == ("", "no extractable text could be read from this file") and not seen
        assert not os.path.exists(DA.PARSED_DIR)
    t.run(body, store=False)


def test_what_is_said():
    def says(status="ok", warnings=(), name="a.docx", **meta):
        return DS.describe(docparse.Parsed(status, [], meta, list(warnings)).header(), name)
    assert says() == "" and says(warnings=["plain"]) == ""
    assert says("damaged") == "The file is damaged or not a real DOCX file, so its text could not be read."
    assert says(warnings=["pages_cut"], pages=2400, pages_read=2000) == "Only the first 2000 of 2400 pages were read."
    assert says(warnings=["text_cut"], hidden={"tiny": 3}) == (
        "Only the beginning was read. The file contains text that is not visible to a reader. It was left out.")
    assert says(warnings=["page_failed"]) == "Some pages could not be read."
    assert DS._about(docparse.Parsed("ok", [], {}, ["page_failed"]).header(), "a.pdf")["reason"] == "page_failed"
    assert all(says(s) for s in docparse.STATUSES if s != "ok")


def test_a_pdf_with_a_table_of_numbers_is_in_the_prompt():
    from chat_service import _resolve_user_content_images
    rows = [[str(n), f"{n * 1.5:.2f}", f"{n * 0.25:.3f}"] for n in range(1, 51)]
    page = d.grid(72, 780, [100, 100, 100], 14, 50) + d.cells(72, 780, [100, 100, 100], 14, rows)

    async def body():
        async def put(*a, **k):
            return "It is in the code sandbox."
        out = {}
        for name, data in (("n.pdf", pdf(page)), ("n.txt", "\n".join(" ".join(x) for x in rows).encode())):
            up = await upload(name, data)
            with patch("chat_service._attach_to_sandbox", put):
                blocks, _ = await _resolve_user_content_images(
                    content=[{"type": "document", "document_id": up["document_id"], "filename": name}],
                    user_email=ANN, conversation_id="c", ephemeral=False)
            out[name] = "\n".join(b.get("text", "") for b in blocks)
        assert "50 | 75.00 | 12.500" in out["n.pdf"] and "1 | 1.50 | 0.250" in out["n.pdf"], out["n.pdf"]
        assert "Attached data file" not in out["n.pdf"] and out["n.txt"].startswith("[Attached data file")
    t.run(body, store=False)


# --- the operator's command -----------------------------------------------------------------------

def test_the_operator_command():
    script = d.REPO / "backend" / "scripts" / "maintenance" / "reparse_user_docs.py"
    if not script.is_file():
        print("[SKIP] the scripts are not next to this checkout")
        return
    spec = importlib.util.spec_from_file_location("reparse_user_docs", script)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    async def body():
        async def call(*args) -> str:
            out = io.StringIO()
            with patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(out):
                assert await tool.main() == 0
            return out.getvalue()
        up = await upload("new.txt", b"zebra")
        with patch.object(DA.shutil, "rmtree", side_effect=OSError("busy")):
            assert await DA.delete(ANN, doc(5))
        points = len(list(DA.scroll_points()))
        with counted() as seen:
            dry = await call("--dry-run")
            assert not seen and ".pdf not stored: 1" in dry and "would be read again" in dry
            assert not parsed_file(ANN, doc(1)).exists() and len(os.listdir(DA.PARSED_DIR)) == 1
            real = await call()
        assert "new.txt" not in seen and "ann-old-project.txt" not in seen, "done already, and deleted"
        assert "ann-paper.txt" in seen and "ann-scan.pdf" in seen and "ann-gel.png" not in seen
        assert "damaged: 1" in real and "not changed" in real
        assert not any(w in dry + real for w in ("ann-", "ben-", "zebra")), "no names and no text"
        assert parsed_file(ANN, doc(1)).exists() and not parsed_file(ANN, doc(5)).exists()
        assert len(list(DA.scroll_points())) == points
        with counted() as seen:
            again = await call()
        assert seen == ["ann-scan.pdf"] and "1 document(s) were read again" in again, "only what failed"
        assert up["document_id"] not in again
    t.run(body)


# --- papers ------------------------------------------------------------------------------------------

def test_papers_are_read_as_before():
    recorded = json.loads((d.HERE / "data" / "documents_before_c3.json").read_text("utf-8"))["paper_path"]
    assert {n: hashlib.sha256(inspect.getsource(getattr(DS, n)).encode()).hexdigest() for n in recorded} == recorded, (
        "the paper path changed: paper answers and the paper benchmarks depend on it")
    assert set(recorded) == {"_extract_pdf", "_extract_pdf_text_layer", "chunk_text"}
    trees = [inspect.getsource(m) for m in (source, paper_reading)]     # the reader of papers is in the second
    assert [t.count("document_store._extract_pdf(") for t in trees] == [0, 1] and "docparse" not in "".join(trees)

    async def body():
        calls = []

        async def extract(data):
            calls.append(data)
            return "The full text of a paper. " * 20
        # The text layer is what is left without GROBID.
        assert DS._extract_pdf_text_layer(GOOD) == "The zebra enzyme was measured on Monday."
        with patch.object(DS, "GROBID_URL", "http://127.0.0.1:9"):
            assert await DS._extract_pdf(GOOD) == "The zebra enzyme was measured on Monday."
        with counted() as seen, patch.object(DS, "_extract_pdf", extract):
            await upload("a-paper.pdf", GOOD)
        assert seen == ["a-paper.pdf"] and not calls, "an upload is a document, a paper too"
    t.run(body, store=False)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
