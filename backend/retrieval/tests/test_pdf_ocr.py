"""Scanned pages of uploaded PDFs: which pages are scans, that OCR reads those and no others,
that their text comes to its place, in every index, and what is said while it is not there.

    docker exec munin-retrieval python /app/tests/test_pdf_ocr.py
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import io
import logging
import os
import re
import sys
import time
from pathlib import Path
from unittest.mock import patch

import document_testing as t
import docparse_testing as d
from docparse_testing import H, W, parse, pdf, scans, text
from document_testing import ANN, BEN, DA, DS

import doc_index  # noqa: E402
import doc_ocr  # noqa: E402
import docparse  # noqa: E402
from mcp.context import current_user_email  # noqa: E402

source = importlib.import_module("mcp.tools.source")     # the package exports the function
documents = importlib.import_module("mcp.tools.documents")

OLD, NEW = doc_index.INDEXES["bge-base"], doc_index.INDEXES["granite-107m"]
REAL = {"deu", "eng"} <= doc_ocr.installed()
PROSE = "".join(text(72, 700 - 16 * n, f"Line {n} of a page that has its own text, written by a program.") for n in range(9))
GERMAN = "".join(text(72, 700 - 24 * n, line, 14) for n, line in enumerate((
    "Prüfbericht über die Kühlräume", "Die Türdichtung war brüchig.", "Größe der Öffnung: 4,6 Meter")))
GOT = ("Prüfbericht über die Kühlräume", "Die Türdichtung war brüchig.", "Größe der Öffnung: 4,6 Meter")
MIXED = scans(PROSE, (GERMAN, ""), PROSE.replace("Line", "Row"))


def picture(content: str) -> bytes:
    """A page with /Im, a grey image, at different sizes."""
    return pdf(PROSE, content)


# --- which pages are scans ----------------------------------------------------------------------

def test_which_pages_are_scans():
    full = f"q {W} 0 0 {H} 0 0 cm /Im Do Q\n"
    layer = text(72, 700, "Words that were recognised before")
    for name, page, want in (
            ("a picture of the page", full, "2"),
            ("with a header and a page number", full + text(60, 815, "Project Falcon, confidential, page 2 of 5", 9), "2"),
            ("in strips", "".join(f"q {W} 0 0 {H / 8} 0 {n * H / 8} cm /Im Do Q\n" for n in range(8)), "2"),
            ("with a white edge", f"q {W - 40} 0 0 {H - 50} 20 25 cm /Im Do Q\n", "2"),
            ("with the layer of an earlier OCR", full + text(72, 700, "Words that were recognised before", before="3 Tr"), ""),
            ("with single unseen letters", full + text(72, 700, "  x 1", before="3 Tr"), "2"),
            ("with such a layer behind the picture", layer + full, ""),
            ("with a layer in white behind it", text(72, 700, "Words that were recognised before", before="1 g") + full, ""),
            ("a figure in the margins of a page", f"q {W - 144} 0 0 {H - 200} 72 120 cm /Im Do Q\n" + text(72, 90, "Figure 1"), ""),
            ("a page of text on a picture", full + PROSE, ""),
            ("an empty page", "", ""),
            ("a page with a line", "72 700 m 500 700 l S\n", "")):
        got = parse(picture(page))
        assert got.meta["scans"] == want and got.meta.get("scan_pages") == (1 if want else None), (name, got.meta)
    # In a file without any text everything that is drawn may be letters.
    got = parse(pdf("72 700 m 500 700 l S\n", "", "q 200 0 0 200 100 100 cm /Im Do Q\n"))
    assert (got.meta["scans"], got.meta["scan_pages"]) == ("1,3", 2), got.meta
    got = parse(pdf("", ""))
    assert got.meta == {"pages": 2, "pages_read": 2, "scans": ""}, "nothing to read"


def test_the_limits_of_scans():
    from docparse import pdf as reader
    full = f"q {W} 0 0 {H} 0 0 cm /Im Do Q\n"
    with patch.object(reader, "MAX_SCANS", 3):
        got = reader.parse(pdf(full, full, PROSE, full, full), reader.reader(), time.monotonic() + 20)
    assert (got.meta["scans"], got.meta["scan_pages"]) == ("1-2,4", 4)
    # Larger than A2, and small but with a picture of 7,200 dots per inch.
    with patch.object(d, "W", 2400), patch.object(d, "H", 2400):
        got = parse(d.pdf("q 2400 0 0 2400 0 0 cm /Im Do Q\n"))
    assert (got.meta["scans"], got.meta["scan_pages"]) == ("", 1), got.meta
    got = parse(pdf(full + "q 0.01 0 0 0.01 9 9 cm /Im Do Q\n"))
    assert (got.meta["scans"], got.meta["scan_pages"]) == ("", 1), got.meta


def test_page_numbers_are_written_short():
    for pages, said in (([], ""), ([3], "3"), ([1, 2, 3, 7, 9, 10], "1-3,7,9-10")):
        assert docparse.ranges(pages) == said and docparse.pages_in(said) == set(pages)
    head = docparse.Parsed("ok", [], {"scans": docparse.ranges(list(range(1, 2 * docparse.MAX_SCANS, 2)))}).dump()
    assert docparse.load(head).meta["scans"].endswith("599") and len(head) < docparse.MAX_HEADER
    for bad in ("1;2", "a", "1-2-3", "--pages"):
        try:
            docparse.load(docparse.Parsed("ok", [], {"scans": bad}).dump())
        except ValueError:
            continue
        raise AssertionError(bad)


# --- the whole way, with the real programs --------------------------------------------------------

def needs_tesseract(fn):
    def test():
        if REAL:
            return fn()
        print("[SKIP] ocrmypdf with German and English is not installed")
    test.__name__ = fn.__name__
    return test


async def model_sees(document_id: str, filename: str) -> str:
    from chat_service import _resolve_user_content_images
    blocks, _ = await _resolve_user_content_images(
        content=[{"type": "document", "document_id": document_id, "filename": filename}],
        user_email=ANN, conversation_id="", ephemeral=True)
    return "\n".join(b.get("text", "") for b in blocks)


@needs_tesseract
def test_one_scanned_page_in_a_normal_pdf():
    async def body():
        with patch.object(DA, "WRITTEN", (NEW, OLD)):
            before = (await DS.docparse_run.parse(await stored(MIXED), ".pdf")).blocks
            up = await DS.upload_document("mixed.pdf", MIXED, ANN, "c1")
            assert (up["status"], up["ocr_pending"]) == ("embedded", True) and "reason" not in up
            assert up["note"].startswith("1 of the 3 pages of this PDF is a scan. Text recognition (OCR) is still running"), up
            DS._reading[up["document_id"]] = ANN       # as start_ocr does
            said = await model_sees(up["document_id"], "mixed.pdf")
            assert "OCR) is still running" in said and "Line 3 of a page" in said and "brüchig" not in said
            token = current_user_email.set(ANN)
            try:
                assert "1 uploaded document(s)" in (await documents.search_user_docs("Türdichtung"))["note_scans"]
                assert "still running" in (await documents.list_documents())["documents"][0]["note"]
                out = await DS.ocr_and_embed(up["document_id"], ANN, "c1")
                assert out["ocr"] == "embedded" and out["chunks"], out
                found = await documents.search_user_docs("Türdichtung brüchig")
                assert "note_scans" not in found and any("Türdichtung war brüchig" in r["content"] for r in found["results"])
                assert not (await documents.list_documents())["documents"][0].get("note")
                got = await source._fetch_user_document(up["document_id"], source.AgentTrace("source"))
            finally:
                current_user_email.reset(token)
            path = await DA.file_path(ANN, up["document_id"])
            doc = DA.load_parsed(path)
            assert [b for b in doc.blocks if b.page != 2] == before, "the other pages are as they were"
            assert [b.page for b in doc.blocks] == sorted(b.page for b in doc.blocks)
            assert all(line in doc.text() for line in GOT), doc.text()
            assert (doc.meta["ocr"], doc.meta["ocr_by"], doc.meta["scans"]) == (True, "deu+eng.2", "2")
            assert "brüchig" in got["full_text"] and "note" not in got
            said = await model_sees(up["document_id"], "mixed.pdf")
            assert "4,6 Meter" in said and "OCR" not in said
            where = DA.search_filter(ANN, document_id=up["document_id"])
            for index in (NEW, OLD):
                points = list(DA.scroll_points(where, index=index))
                assert {p["conversation_id"] for p in points} == {"c1"}
                assert any("Größe der Öffnung" in p["chunk_text"] for p in points), index.collection
                assert {p["total_chunks"] for p in points} == {len(points)}, "no passage of the first reading is left"
            again = await DS.ocr_and_embed(up["document_id"], ANN, "c1")
            assert again["ocr"] == "skipped"
    t.run(body, store=False)


async def stored(data: bytes) -> str:
    """The same file as a document of somebody else, to compare with."""
    up = await DS.upload_document("other.pdf", data, BEN)
    return await DA.file_path(BEN, up["document_id"])


@needs_tesseract
def test_a_header_on_a_scan_and_files_that_ocrmypdf_refuses():
    head = text(60, 815, "Project Falcon, page 7", 9)
    signed = scans((GERMAN, head)).replace(
        b"<</Type/Catalog", b"<</AcroForm<</SigFlags 3/Fields[]>>/Type/Catalog")

    async def body():
        up = await DS.upload_document("signed.pdf", signed, ANN)
        assert up["status"] == "embedded" and up["ocr_pending"]
        assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
        got, _ = await DS.read_document(await DA.file_path(ANN, up["document_id"]))
        assert "Project Falcon, page 7" in got and all(line in got for line in GOT), got
    t.run(body, store=False)


@needs_tesseract
def test_a_portion_does_not_change_the_pages_of_the_one_before():
    data = scans((GERMAN, ""), PROSE, (GERMAN.replace("4,6", "7,8"), ""))
    texts = []

    async def body():
        for portion in (1, 10):
            with patch.object(doc_ocr, "PORTION", portion):
                up = await DS.upload_document("two.pdf", data, ANN)
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
            doc = DA.load_parsed(await DA.file_path(ANN, up["document_id"]))
            texts.append([(b.page, b.text) for b in doc.blocks])
            DA.evict_ocr_cache(data)
        assert texts[0] == texts[1] and {1, 2, 3} == {n for n, _ in texts[0]}, texts
        assert "7,8 Meter" in texts[0][-1][1]
    t.run(body, store=False)


@needs_tesseract
def test_a_scan_that_is_upside_down():
    # Tesseract is only sure of the direction with enough lines; a short note stays as it is.
    page = "".join(text(60, 780 - 18 * n, f"Item {n + 100}: the pump in the cellar was cleaned and works again.") for n in range(40))

    async def body():
        up = await DS.upload_document("turned.pdf", scans((f"q -1 0 0 -1 {W} {H} cm\n{page}\nQ", "")), ANN)
        await DS.ocr_and_embed(up["document_id"], ANN)
        got, _ = await DS.read_document(await DA.file_path(ANN, up["document_id"]))
        assert "Item 120: the pump in the cellar was cleaned" in got, got
    t.run(body, store=False)


@needs_tesseract
def test_a_blank_scan_is_read_once_and_said_to_be_empty():
    async def body():
        up = await DS.upload_document("blank.pdf", scans(("", "")), ANN)
        assert (up["reason"], up["ocr_pending"]) == ("no_text_layer", True)
        assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "empty"
        path = await DA.file_path(ANN, up["document_id"])
        assert (await DS.read_document(path)) == ("", "This PDF is a scan. Text recognition (OCR) found no text in it.")
        assert not DS.scans_due(DA.load_parsed(path).meta)
    t.run(body, store=False)


# --- without the programs ---------------------------------------------------------------------------

@contextlib.contextmanager
def ocr(words: str = "zebra from the scan", langs=("deu", "eng"), wanted: str = "deu+eng", works: bool = True,
        silent=(), broken=()):
    """Stands in for OCRmyPDF. Yields the pages it was asked for. ``silent``: pages without a word;
    ``broken``: pages it fails on."""
    asked = []

    def run(command, tmp, seconds):
        pages, result = command[command.index("--pages") + 1], command[-1]
        asked.append((command[command.index("-l") + 1], pages))
        if works and not docparse.pages_in(pages) & set(broken):
            line = f"q {W} 0 0 {H} 0 0 cm /Im Do Q " + text(72, 700, words, before="3 Tr")
            count = max(docparse.pages_in(pages))
            Path(result).write_bytes(pdf(*["" if n in silent else line for n in range(1, count + 1)]))
            return 0, ""
        return 7, "broken"
    with patch.object(doc_ocr, "installed", lambda: frozenset(langs)), patch.object(doc_ocr, "WANTED", wanted), \
            patch.object(doc_ocr, "_run", run):
        yield asked


SCAN = pdf(f"q {W} 0 0 {H} 0 0 cm /Im Do Q")
HALF = pdf(PROSE, f"q {W} 0 0 {H} 0 0 cm /Im Do Q")


def scan_of(pages: int) -> bytes:
    return pdf(*[f"q {W} 0 0 {H} 0 0 cm /Im Do Q"] * pages)


async def by_an_older_version(path: str) -> None:
    """The stored text and the copy as the version before 1.1.0 left them: it knew no scans."""
    kept = DA.load_parsed(path)
    for key in ("scans", "scan_pages", "scans_unread", "scans_empty", "ocr_by"):
        kept.meta.pop(key, None)
    DA.save_parsed(path, kept)
    digest = DA.ocr_digest(Path(path).read_bytes())
    for f in Path(DA.OCR_CACHE_DIR).glob(digest + "_*"):
        f.rename(f.with_name(digest + "_ocr.pdf"))


def test_only_pdfs_with_scans_wait_for_ocr():
    async def body():
        with ocr() as asked:
            for name, data, pending in (("scan.pdf", SCAN, True), ("half.pdf", HALF, True), ("text.pdf", pdf(PROSE), False),
                                        ("empty.pdf", pdf(""), False), ("note.docx", d.docx(d.p(d.r(""))), False),
                                        ("broken.pdf", b"%PDF-1.4 nothing", False)):
                up = await DS.upload_document(name, data, ANN)
                assert ("ocr_pending" in up, up["document_id"] in DS._reading) == (pending, False), up
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == ("embedded" if pending else "skipped"), name
            assert asked == [("deu+eng", "1"), ("deu+eng", "2")] and not DS._reading
            listed = {x["filename"]: x.get("reason") for x in await DS.list_documents(ANN)}
            assert listed["empty.pdf"] == "no_text_extracted" and listed["scan.pdf"] is None
        with ocr(langs=()):
            up = await DS.upload_document("scan.pdf", SCAN, ANN)
            assert up["reason"] == "no_text_extracted" and "ocr_pending" not in up
            assert up["note"] == "This PDF is a scan, and that text was not read."
            up = await DS.upload_document("half.pdf", HALF, ANN)
            assert up["status"] == "embedded" and up["note"] == "1 of the 2 pages of this PDF is a scan, and that text was not read."
    t.run(body, store=False)


def test_what_is_said_about_the_limits():
    head = {"pages": 400, "scans": "1-300", "scan_pages": 400, "scans_unread": 100, "ocr": True, "ocr_by": "eng.2", "chars": 9}
    said = DS._about_scans(head, False)
    assert "100 scanned pages were not read, because of a limit (at most 300 pages" in said and "A3 at 500 dpi" in said
    assert DS._about_scans({**head, "scans_unread": 0}, False) == ""
    assert DS._about_scans({**head, "scans_unread": 0, "scans_empty": 2}, False).endswith("found no text on 2 scanned pages.")
    # One page, too large: the reason is what helps the user.
    assert "1 scanned page was not read, because of a limit" in DS._about_scans({"pages": 1, "scans": "", "scan_pages": 1}, False)
    # Read by an older version: nothing is known, so nothing is said.
    assert DS._about_scans({"pages": 4, "ocr": True, "chars": 9}, False) == ""


def test_a_failure_is_said_and_can_be_repeated():
    async def body():
        with ocr(works=False):
            up = await DS.upload_document("half.pdf", HALF, ANN)
            out = await DS.ocr_and_embed(up["document_id"], ANN)
            assert (out["ocr"], out["reason"]) == ("failed", "ocr") and not DS._reading and not os.listdir(DA.OCR_CACHE_DIR)
        path = await DA.file_path(ANN, up["document_id"])
        assert (await DS.read_document(path))[1].endswith("is a scan, and that text was not read.")
        with ocr():
            # The index fails after OCR: the text is there for the prompt, and the document stays due.
            with patch.object(DS, "index_document", side_effect=ConnectionError("down")):
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["reason"] == "index"
            text_, note = await DS.read_document(path)
            assert "zebra from the scan" in text_ and note == "" and DS.scans_due(DA.load_parsed(path).meta)
            assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
            assert any("zebra" in p["chunk_text"] for p in t.points_of(up["document_id"]))
            assert not DS.scans_due(DA.load_parsed(path).meta)
    t.run(body, store=False)


def test_one_at_a_time_and_nobody_waits_behind_all_files_of_another():
    order, running = [], []

    real = doc_ocr.ocr_pdf

    def one(raw, pages, seconds):
        running.append(1)
        assert len(running) == 1
        time.sleep(0.01)
        order.append(max(docparse.pages_in(pages)))
        running.pop()
        return real(raw, pages, seconds)

    async def body():
        # The number of pages tells the files apart. Ann's first has three portions.
        users = {}
        for user, pages in ((ANN, 25), (ANN, 2), (BEN, 3)):
            users[(await DS.upload_document(f"{pages}.pdf", scan_of(pages), user))["document_id"]] = user
        with patch.object(DS, "ocr_pdf", one):
            await asyncio.gather(*(DS.ocr_and_embed(i, user) for i, user in users.items()))
        # Whose file is ready first differs. Ben waits for one portion of Ann's at most.
        assert order in ([25, 3, 25, 25, 2], [3, 25, 25, 25, 2]), order
        assert not DS._reading
    with ocr() as asked:
        t.run(body, store=False)
    pages = [p for _, p in asked]
    assert pages.index("1-3") < 2 and [p for p in pages if p != "1-3"] == ["1-10", "11-20", "21-25", "1-2"], pages


def test_what_is_read_when_the_time_is_over_stays_and_the_next_call_goes_on():
    async def body():
        up = await DS.upload_document("long.pdf", scan_of(25), ANN)
        path = await DA.file_path(ANN, up["document_id"])
        for stop, limit in (({"broken": {15}}, 99), ({}, 0.0001)):      # a page OCR fails on, and the time
            with ocr(**stop), patch.object(DS, "TIMEOUT_SEC", limit):
                if limit < 1:       # the first portion is done, so the time is over in the second
                    os.unlink(next(Path(DA.OCR_CACHE_DIR).glob("*")))
                out = await DS.ocr_and_embed(up["document_id"], ANN)
            assert out["ocr"] == "partly" and out["chunks"], out
            text_, note = await DS.read_document(path)
            assert text_.count("zebra") == 10 and "15 scanned pages were not read" in note and "stopped early" in note, note
            assert DS.scans_due(DA.load_parsed(path).meta)
        with ocr() as asked:
            assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
            assert [p for _, p in asked] == ["11-20", "21-25"]
        text_, note = await DS.read_document(path)
        assert text_.count("zebra") == 25 and note == "" and not DS.scans_due(DA.load_parsed(path).meta)
        assert len(os.listdir(DA.OCR_CACHE_DIR)) == 1
    t.run(body, store=False)


def test_a_page_keeps_its_old_text_until_there_is_a_new_one():
    async def body():
        with ocr("before", langs=("eng",)):
            up = await DS.upload_document("scan.pdf", scan_of(5), ANN)
            await DS.ocr_and_embed(up["document_id"], ANN)
        path = await DA.file_path(ANN, up["document_id"])
        await by_an_older_version(path)

        def pages() -> dict:
            return {b.page: b.text for b in DA.load_parsed(path).blocks}
        # The parser runs in a child, so the limit is set in what it returns.
        real = DS.docparse_run.parse

        async def limited(p, *args):
            got = await real(p, *args)
            if p == path:
                got.meta["scans"] = "1-3"
            return got
        with patch.object(DS.docparse_run, "parse", limited):
            with ocr(works=False):
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "failed"
                assert pages() == {n: "before" for n in range(1, 6)}, "OCR failed"
            with ocr("after", silent={2}):
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded"
            want = {1: "after", 2: "before", 3: "after", 4: "before", 5: "before"}
            assert pages() == want, pages()
            assert sum(p["chunk_text"].count("before") for p in t.points_of(up["document_id"])) == 3
            assert (await DS.read_document(path))[1] == "" and not DS.scans_due(DA.load_parsed(path).meta)
            await DS.parse_again(path)
            assert pages() == want, "also when the file is parsed again"
    t.run(body, store=False)


def test_a_page_without_a_word_is_said():
    async def body():
        with ocr(silent={2}):
            up = await DS.upload_document("scan.pdf", scan_of(3), ANN)
            await DS.ocr_and_embed(up["document_id"], ANN)
        note = (await DS.read_document(await DA.file_path(ANN, up["document_id"])))[1]
        assert note == "This PDF is a scan. Text recognition (OCR) found no text on 1 scanned page.", note
    t.run(body, store=False)


def test_without_an_encoder_a_scan_stays_due():
    async def body():
        with ocr():
            up = await DS.upload_document("scan.pdf", SCAN, ANN)
            with patch.object(DS, "get_doc_encoder", lambda name: None):
                assert (await DS.ocr_and_embed(up["document_id"], ANN))["reason"] == "index"
            assert DS.scans_due(DA.load_parsed(await DA.file_path(ANN, up["document_id"])).meta)
            assert (await DS.ocr_and_embed(up["document_id"], ANN))["ocr"] == "embedded" and t.points_of(up["document_id"])
    t.run(body, store=False)


def test_the_same_file_of_two_users_reaches_the_index_of_both():
    async def body():
        ids = {}
        with ocr("before", langs=("eng",)):
            for user in (ANN, BEN):
                ids[user] = (await DS.upload_document("scan.pdf", SCAN, user))["document_id"]
                await DS.ocr_and_embed(ids[user], user)
        for user, i in ids.items():
            await by_an_older_version(await DA.file_path(user, i))
        with ocr("after") as asked:
            for user, i in ids.items():     # the second finds the copy of the first
                await DS.parse_again(await DA.file_path(user, i))
                assert (await DS.ocr_and_embed(i, user))["ocr"] == "embedded"
                assert [p["chunk_text"] for p in t.points_of(i)] == ["after"]
            assert len(asked) == 1
    t.run(body, store=False)


def test_nobody_is_told_that_ocr_runs_when_it_does_not():
    import main
    from fastapi import BackgroundTasks, UploadFile

    async def said() -> bool:
        return "note_scans" in await documents.search_user_docs("zebra")

    async def body():
        token = current_user_email.set(ANN)
        try:
            with ocr(), patch.object(main, "_require_user_email", lambda _: ANN):
                with patch.object(main.upload_tracker, "is_cancelled", lambda *_: True):
                    out = await main.api_upload_document(
                        None, BackgroundTasks(), UploadFile(io.BytesIO(SCAN), filename="scan.pdf"), None, None, "upload-1234567890")
                assert out.status_code == 409 and not DS._reading and not await said()
                out = await main.api_upload_document(
                    None, BackgroundTasks(), UploadFile(io.BytesIO(SCAN), filename="scan.pdf"), None, None, None)
                assert "ocr_pending" not in out and await said()
                await asyncio.gather(*DS._ocr_tasks)
                assert t.points_of(out["document_id"]) and not await said()
                # Deleted while it waits. Another file: the text of the first is there already.
                await DS._ocr_place.acquire()
                out = await main.api_upload_document(
                    None, BackgroundTasks(), UploadFile(io.BytesIO(scan_of(2)), filename="new.pdf"), None, None, None)
                assert await said()
                await DA.delete(ANN, out["document_id"])
                assert not await said()
                DS._ocr_place.release()
                await asyncio.gather(*DS._ocr_tasks)
                assert not t.points_of(out["document_id"]) and not DS._reading
        finally:
            current_user_email.reset(token)
    t.run(body, store=False)


def test_a_scan_that_the_model_made_is_read_too():
    import artifact_store
    import httpx
    artifacts = importlib.import_module("mcp.tools.artifacts")

    async def row(**_):
        return {"source": "sandbox_generated", "external_url": "/api/artifacts/c1/a1", "filename": "plot.pdf"}

    async def body():
        answer = httpx.MockTransport(lambda _: httpx.Response(200, content=SCAN))
        client = httpx.AsyncClient
        with ocr(), patch.object(artifacts, "_require_persistent_conversation", lambda: (ANN, "c1", None)), \
                patch.object(artifact_store, "get_artifact_version", row), \
                patch.object(httpx, "AsyncClient", lambda **_: client(transport=answer)):
            out = await artifacts.save_artifact_to_documents("art_1")
            assert out["saved"] and out["document_id"] in DS._reading
            await asyncio.gather(*DS._ocr_tasks)
        assert not DS._reading and [p["conversation_id"] for p in t.points_of(out["document_id"])] == ["c1"]
    t.run(body, store=False)


def test_when_the_time_is_over_all_programs_end():
    def alive() -> int:
        return sum("sleep 77" in p.read_text().replace("\0", " ") for p in Path("/proc").glob("[0-9]*/cmdline") if p.exists())
    with patch.dict(os.environ, {"NEO4J_PASSWORD": "secret"}):
        code, said = doc_ocr._run(["sh", "-c", "sleep 77 & sleep 77"], "/tmp", 0.5)
        assert code is None and "stopped after" in said
        time.sleep(0.2)
        assert not alive()
        assert "secret" not in doc_ocr._run(["sh", "-c", "env >&2"], "/tmp", 9)[1]


# --- languages and the cache ----------------------------------------------------------------------------

def test_a_language_that_is_missing_is_said_loudly():
    seen: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = seen.append
    doc_ocr.logger.addHandler(handler)
    old = doc_ocr.logger.level
    doc_ocr.logger.setLevel(logging.INFO)
    try:
        for langs, wanted, used, level, words in (
                (("deu", "eng"), "deu+eng", "deu+eng.2", "INFO", "OCR: deu+eng"),
                (("deu", "eng"), "fra+deu", "deu.2", "ERROR", "no data for fra"),
                (("deu", "eng"), "fra, eng", "eng.2", "ERROR", "read as eng only"),
                (("eng",), "german", None, "ERROR", "will have no text"),
                ((), "deu+eng", None, "ERROR", "is not installed")):
            seen.clear()
            with ocr(langs=langs, wanted=wanted):
                assert doc_ocr.made_with() == used and doc_ocr.ocr_available() == bool(used)
                doc_ocr.report()
            [record] = seen
            assert record.levelname == level and words in record.getMessage(), record.getMessage()
    finally:
        doc_ocr.logger.removeHandler(handler)
        doc_ocr.logger.setLevel(old)


def test_the_same_default_in_the_image_the_compose_file_and_the_code():
    if not (d.REPO / "backend" / "docker").is_dir():
        print("[SKIP] no checkout")
        return
    image = (d.REPO / "backend/retrieval/Dockerfile").read_text()
    compose = (d.REPO / "backend/docker/docker-compose.yml").read_text()
    assert re.findall(r"ARG OCR_LANGUAGES=(\S+)", image) == ["deu+eng"]
    assert re.findall(r"\$\{OCR_LANGUAGES:-([^}]+)\}", compose) == ["deu+eng"] * 2
    assert 'os.getenv("OCR_LANGUAGES") or "deu+eng"' in Path(doc_ocr.__file__).read_text()


def test_a_copy_belongs_to_its_languages():
    t.run(_cache, store=False)


async def _cache():
    before_1_1 = Path(DA.OCR_CACHE_DIR, DA.ocr_digest(SCAN) + "_ocr.pdf")
    other = Path(DA.OCR_CACHE_DIR, "f" * 16 + "_ocr.pdf")
    for f in (before_1_1, other):
        f.write_bytes(b"old")
    with ocr() as asked:
        assert DS.ocr_pdf(SCAN, "1", 9) == DS.ocr_pdf(SCAN, "1", 9) == "" and len(asked) == 1
        assert not before_1_1.exists() and other.exists()
        [mine] = set(os.listdir(DA.OCR_CACHE_DIR)) - {other.name}
        assert mine == DA.ocr_digest(SCAN) + "_deu+eng.2_1_ocr.pdf"
    with ocr(langs=("eng",)) as asked:
        assert DS.ocr_pdf(SCAN, "1", 9) == "" and asked == [("eng", "1")]
        assert set(os.listdir(DA.OCR_CACHE_DIR)) == {other.name, DA.ocr_digest(SCAN) + "_eng.2_1_ocr.pdf"}
        # It goes with the document.
        up = await DS.upload_document("scan.pdf", SCAN, ANN)
        assert await DA.delete(ANN, up["document_id"]) and os.listdir(DA.OCR_CACHE_DIR) == [other.name]


# --- scans from before -------------------------------------------------------------------------------------

def test_scans_from_before_are_found_and_read_again():
    script = d.REPO / "backend" / "scripts" / "maintenance" / "reread_scans.py"
    if not script.is_file():
        print("[SKIP] the scripts are not next to this checkout")
        return
    spec = importlib.util.spec_from_file_location("reread_scans", script)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    async def call(*args) -> tuple[int, str]:
        out = io.StringIO()
        with patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(out), \
                patch.object(tool.chat_store, "close_db", _nothing):
            return await tool.main(), out.getvalue()

    async def body():
        with patch.object(DA, "WRITTEN", (NEW, OLD)), ocr("Pruefbericht ueber zebra", langs=("eng",)):
            scan = await DS.upload_document("secretname.pdf", SCAN, ANN, "c1", "p1")
            await DS.ocr_and_embed(scan["document_id"], ANN, "c1", "p1")
            half = await DS.upload_document("half.pdf", HALF, ANN)
            plain = await DS.upload_document("plain.pdf", pdf(PROSE), BEN)
        for user, up in ((ANN, scan), (ANN, half), (BEN, plain)):
            await by_an_older_version(await DA.file_path(user, up["document_id"]))
        path = await DA.file_path(ANN, scan["document_id"])
        with patch.object(DA, "WRITTEN", (NEW, OLD)), ocr("Prüfbericht über zebra") as asked:
            state = [Path(p).read_bytes() for p in Path(DA.PARSED_DIR).rglob("*.parsed")]
            rc, said = await call("--dry-run")
            assert rc == 0 and "To read: 1 read with other languages" in said and "To read: 1 with scans that" in said, said
            assert not asked and state == [Path(p).read_bytes() for p in Path(DA.PARSED_DIR).rglob("*.parsed")]
            assert (await DS.read_document(path))[0] == "Pruefbericht ueber zebra", "until then the old text"
            rc, said = await call()
            assert rc == 0 and "Done: 2 embedded" in said and len(asked) == 2, said
            assert not re.search(r"doc_[0-9a-f]{12}|secretname|zebra|u1", said), said
            assert (await DS.read_document(path))[0] == "Prüfbericht über zebra"
            for index in (NEW, OLD):
                where = DA.search_filter(ANN, document_id=scan["document_id"])
                [p] = DA.scroll_points(where, index=index)
                assert (p["chunk_text"], p["conversation_id"]) == ("Prüfbericht über zebra", "c1")
                assert p["upload_time"] == next(DA.scroll_points(where, index=NEW))["upload_time"]
            rc, said = await call()
            assert rc == 0 and "Every scan is read." in said and len(asked) == 2, said
        with patch.object(DA, "WRITTEN", (NEW, OLD)), ocr(works=False, langs=("deu", "eng", "fra"), wanted="fra"):
            rc, said = await call()
            assert rc == 1 and "Done: 2 failed" in said and (await DS.read_document(path))[0] == "Prüfbericht über zebra"
    t.run(body, store=False)


async def _nothing() -> None:
    """The test still needs the database that the script closes."""


if __name__ == "__main__":
    sys.exit(t.main(globals()))
