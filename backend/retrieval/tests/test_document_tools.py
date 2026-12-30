"""Which file, where exactly, and what does it say there (core slice C7): the modes of
search_user_docs, and source with mode "text"."""
import asyncio
import importlib
import json
import sys
import time
from contextlib import contextmanager
from unittest.mock import patch

import document_testing as t
from document_testing import ANN, BEN, DA, DS, doc, withhold_ext
from docparse_testing import pdf, text

import doc_index  # noqa: E402
import doc_reading as R  # noqa: E402
import docparse  # noqa: E402
import tool_result  # noqa: E402
from docparse import Block, Parsed  # noqa: E402
from mcp.context import current_project_id, current_user_email  # noqa: E402
from mcp.executor import execute_mcp_tool  # noqa: E402

documents = importlib.import_module("mcp.tools.documents")
NEW = doc_index.INDEXES["granite-107m"]
FOREVER = float("inf")


def places(words: str, phrase: str) -> list[str]:
    """What was found, as it stands in the text."""
    doc_ = Parsed("ok", [Block(words)])
    with patch.object(R, "CONTEXT", 0):
        count, found, complete = R.find(doc_, R.wanted(phrase), 99, FOREVER)
    assert complete and count == len(found)
    return [words[f["start"]:][:len(f["content"])] for f in found]


@contextmanager
def as_user(user=ANN, project=None):
    tokens = current_user_email.set(user), current_project_id.set(project)
    try:
        yield
    finally:
        current_user_email.reset(tokens[0])
        current_project_id.reset(tokens[1])


async def call(name: str, user=ANN, project=None, **arguments) -> dict:
    """Through the executor, as the model does it. What the model gets is never cut."""
    with as_user(user, project):
        out = await execute_mcp_tool(name, arguments)
    assert len(tool_result._dumps(out)) <= tool_result.TOOL_RESULT_CHAR_LIMIT, len(tool_result._dumps(out))
    return out


async def exact(query: str, user=ANN, project=None, **kw) -> dict:
    return await call("search_user_docs", user, project, query=query, mode="exact", **kw)


async def read(user=ANN, **ref) -> dict:
    return await call("source", user, refs=[ref], mode="text")


async def upload(name: str, data, user=ANN, *where) -> str:
    return (await DS.upload_document(name, data if isinstance(data, bytes) else data.encode(), user, *where))["document_id"]


def run(body):
    with patch.object(DA, "WRITTEN", (NEW,)):
        t.run(body, store=False)


# --- what an exact search takes for the same ---------------------------------------------------

def test_spellings_that_are_the_same():
    for words, phrase in (
            ("The LP-2201 pump", "lp-2201"), ("Die Größe", "GROESSE"), ("Die Groesse", "größe"), ("Straße", "strasse"),
            ("cafe\u0301", "café"), ("café", "cafe"), ("Gro\u0308ße", "größe"), ("ef\ufb01cient", "efficient"),
            ("CO\u2082 level", "CO2"), ("LP\u20112201", "LP-2201"), ("a \u2013 b", "a - b"), ("5\u00a0mg", "5 mg"),
            ("the \u201cold\u201d pump", '"old" pump'), ("don\u2019t", "don't"), ("two\n\nwords", "two words"),
            ("a\u200bb", "ab"), ("50 \u00b5l", "50 \u03bcl")):
        assert len(places(words, phrase)) == 1, (words, phrase)
    assert places("a LP-2201 b", '"LP-2201"') == ["LP-2201"], "quotation marks around all of it are the model's"
    assert not places("1,5 ml", "1.5 ml") and not places("LP 2201", "LP-2201") and not places("Muller", "Müller")


def test_words_divided_at_a_line_end():
    for words in ("Der Mess-\nwert ist", "Der Mess- \n   wert ist", "Der Mess\u00adwert ist", "Der Mess-\n\nwert ist", "Der Messwert ist"):
        assert len(places(words, "messwert ist")) == 1, words
    for words in ("part LP-\n2201", "part LP-2201"):
        assert len(places(words, "LP-2201")) == 1, words
    assert not places("Mess-wert", "Messwert"), "only at a line end"


def test_numbers_and_parts_of_words():
    assert not places("LP-22010 and 12201", "2201") and len(places("LP-2201, 2201.5", "2201")) == 2
    assert len(places("Messwerte, Sollmesswert", "Messwert")) == 2 and len(places("am 12.03.2026", "2026")) == 1


def test_a_phrase_is_never_a_pattern():
    assert places("a.b axb", "a.b") == ["a.b"] and not places("aaaa", "a+") and len(places("f(x) [1] \\d", "f(x) [1] \\d")) == 1
    for bad in ("", "  ", "...", "\u200b", "x" * 201):
        try:
            R.wanted(bad)
            raise AssertionError(bad)
        except ValueError as e:
            assert "exact search" in str(e)


def test_places_across_the_pieces_that_are_searched():
    with patch.object(R, "WINDOW", 10):
        for lead in range(25):
            for words, phrase in (("Mess-\nwert LP-2201", "messwert lp-2201"), ("Größe ﬁn", "groesse fin"), ("u\u0308ber alle", "über alle")):
                full = "ä " * (lead // 2) + "x" * (lead % 2) + " " + words + " end"
                assert places(full, phrase) == [" ".join(words.split())] or len(places(full, phrase)) == 1, (lead, words)
        assert len(places("aa" * 40, "aa")) == 40


def test_against_a_plain_search():
    import random
    rng = random.Random(7)
    words = ["zebra", "Zebra", "Größe", "LP-1", "enzyme", "ﬁn", "é"]
    with patch.object(R, "WINDOW", 64):
        for _ in range(100):
            full = " ".join(rng.choices(words, k=60))
            assert len(places(full, "zebra")) == full.lower().count("zebra")
            assert [full[p["start"]:].startswith("Größe") for p in R.find(
                Parsed("ok", [Block(full)]), R.wanted("groesse"), 99, FOREVER)[1]] or "Größe" not in full


def test_a_long_text_is_fast_and_the_time_is_kept():
    long = Parsed("ok", [Block("Kühlung zebra enzyme " * 10_000) for _ in range(24)])   # 5 million
    started = time.monotonic()
    count, found, complete = R.find(long, R.wanted("not there"), 5, FOREVER)
    assert (count, found, complete) == (0, [], True) and time.monotonic() - started < 5
    slow = Parsed("ok", [Block("a" * 3_000_000)])
    started = time.monotonic()
    count, _, complete = R.find(slow, R.wanted("a" * 199 + "b"), 5, started + 0.3)
    assert (count, complete) == (0, False) and time.monotonic() - started < 3


def test_dashes_and_spaces_do_not_multiply_the_work():
    for lead in ("-\n" + " " * 30, "-" + " " * 9 + "\n" + " " * 20):
        for dashes in (5, 20, 95):
            started = time.monotonic()
            assert R.find(Parsed("ok", [Block(lead * 1500)]), R.wanted("- " * dashes + "1"), 5, FOREVER)[0] == 0
            assert time.monotonic() - started < 2, dashes
    for words in ("a - b", "a -\n   b", "a - \n b", "a\n- b"):
        assert places(words, "a - b"), words


# --- the tool: exact ----------------------------------------------------------------------------

def test_exact_names_every_place_in_every_document():
    async def body():
        pages = await upload("manual.pdf", pdf(text(72, 700, "Nothing here."), text(72, 700, "The pump LP-2201 is new."),
                                               text(72, 700, "Order LP-2201 again.")))
        note = await upload("note.md", "# Pumps\n\nWe have LP-2201 and LP-22010.")
        named = await upload("LP-2201.png", t.PNG)
        await upload("other.txt", "zebra")
        out = await exact("lp-2201")
        assert (out["documents_with_it"], out["places_in_all"], out["searched"]) == (3, 3, 3)
        first, second, third = out["results"]
        assert (first["document_id"], first["in_filename"], first["count"]) == (named, True, 0)
        assert second["document_id"] == pages and [p["page"] for p in second["places"]] == [2, 3]
        assert third["document_id"] == note and third["places"][0]["heading"] == "Pumps"
        assert "LP-2201.png" in out["not_covered"] and "error" not in out
        # One document, and reading on from the place.
        out = await exact("LP-2201", document_id=pages)
        assert [h["document_id"] for h in out["results"]] == [pages]
        got = await read(document_id=pages, start=out["results"][0]["places"][1]["start"])
        assert got["text"] == "[page 3]\nOrder LP-2201 again."
        out = await exact("LP-9")
        assert out["results"] == [] and "not in the searched texts" in out["note"]
        assert "exact search needs" in (await exact("--"))["error"]
    run(body)


def test_exact_finds_what_is_not_in_the_index():
    async def body():
        i = await upload("a.txt", "zebra " * 50 + "QX-77")
        DA._delete_points(ANN, i)
        assert not (await call("search_user_docs", query="QX-77"))["results"]
        with patch.object(DA, "get_qdrant", lambda: None):
            assert (await exact("QX-77"))["results"][0]["document_id"] == i, "it works without the index too"
    run(body)


def test_exact_says_what_it_did_not_cover():
    async def body():
        cut = await upload("cut.txt", "zebra one")
        old = await upload("old.txt", "zebra two")
        await upload("stock.csv", "name,code\nzebra pump,77\nTris base,12\n")
        await upload("bad.pdf", b"%PDF-1.7 no")
        path = await DA.file_path(ANN, cut)
        doc_ = DA.load_parsed(path)
        doc_.warnings.append("text_cut")
        DA.save_parsed(path, doc_)
        DA._remove_parsed(DA._parsed_of(await DA.file_path(ANN, old)))      # from before the texts were stored
        out = await exact("zebra")
        said = out["not_covered"]
        assert "their text is not stored yet: old.txt" in said and "only read in part when they were uploaded: cut.txt" in said
        assert "could not be read: bad.pdf" in said and "run_python" in out["note_spreadsheets"] and out["documents_with_it"] == 2
        assert (await exact("zebra", document_id=old))["documents_with_it"] == 1, "one that is named is read now"
        with patch.object(documents, "EXACT_LIMIT_S", -1.0):
            out = await exact("zebra")
        assert not out["results"] and "the time was up" in out["not_covered"]
    run(body)


def test_exact_says_that_scanned_pages_are_missing():
    async def body():
        i = await upload("contract.txt", "zebra")
        path = await DA.file_path(ANN, i)
        for meta, reading, missing in (({}, False, False), ({"scan_pages": 1, "scans": "2"}, False, True),
                                       ({"scan_pages": 1, "scans": "2", "ocr_by": "eng.2"}, True, True),
                                       ({"scan_pages": 1, "scans": "2", "ocr_by": "deu+eng.2"}, False, False),
                                       ({"scan_pages": 9, "ocr_by": "deu+eng.2", "scans_unread": 3}, False, True)):
            DA.save_parsed(path, Parsed("ok", [Block("zebra")], meta))
            with patch.object(DS, "_reading", {i: ANN} if reading else {}):
                said = (await exact("lion")).get("not_covered", "")
            assert ("scanned pages" in said) == missing, (meta, said)
    run(body)


def test_exact_fits_into_the_answer_and_keeps_every_document():
    async def body():
        for n in range(14):
            await upload(f"Prüfbericht für Kühlgeräte {n}.txt", "Die Größe \"ü\" beträgt über fünf Öre. " * 40)
        out = await exact("Größe")
        assert (out["documents_with_it"], out["places_in_all"], len(out["results"])) == (14, 560, 10)
        assert all(h["places"] and h["count"] == 40 for h in out["results"])
        out = await exact("Größe", document_id=out["results"][0]["document_id"])
        assert 10 <= len(out["results"][0]["places"]) <= documents.PLACES
    run(body)


def test_exact_in_a_project():
    async def body():
        inside = await upload("in.txt", "zebra QX-77", ANN, None, "p1")
        outside = await upload("out.txt", "zebra QX-77 LP-1", ANN)
        out = await exact("QX-77", project="p1")
        assert [h["document_id"] for h in out["results"]] == [inside] and out["sources_used"] == ["project"]
        assert out["outside_the_project"].startswith("1 more")
        out = await exact("LP-1", project="p1")
        assert [h["document_id"] for h in out["results"]] == [outside] and out["sources_used"] == ["project", "global"]
        assert (await exact("QX-77", project="p1", project_id=None))["documents_with_it"] == 2
        assert (await exact("LP-1", project="p1", document_id=outside))["documents_with_it"] == 1
    run(body)


# --- the tool: files -----------------------------------------------------------------------------

def test_files_has_each_document_once():
    async def body():
        many = await upload("many.txt", "\n\n".join(f"zebra enzyme buffer part {n} " + "filler word " * 60 for n in range(130)))
        few = [await upload(f"few{n}.txt", f"zebra notes number {n}") for n in range(3)]
        out = await call("search_user_docs", query="zebra enzyme buffer")
        assert {h["document_id"] for h in out["results"]} == {many} and len(out["results"]) == 5
        assert all({"start"} <= set(h) for h in out["results"])
        out = await call("search_user_docs", query="zebra enzyme buffer", mode="files")
        ids = [h["document_id"] for h in out["results"]]
        assert ids[0] == many and sorted(ids) == sorted([many, *few]) and "best passage" in out["note_files"]
        assert len(out["results"][0]["content"]) <= documents.FILE_TEXT + 4
        got = await read(document_id=many, start=out["results"][0]["start"])
        assert got["text"].startswith(out["results"][0]["content"][:50])
        assert len((await call("search_user_docs", query="zebra", mode="files", top_k=2))["results"]) == 2
        out = await call("search_user_docs", query="zebra enzyme buffer", document_id=few[1])
        assert {h["document_id"] for h in out["results"]} == {few[1]}
    run(body)


def test_files_fits_into_the_answer_and_keeps_every_document():
    async def body():
        for n in range(25):
            await upload(f"Prüfbericht für Kühlgeräte {n}.md", f"# {'Übergrößenträger für Kühlgeräte ' * 5}\n\n" + "zebra Größe \"ü\" über fünf Öre. " * 30)
            await upload(f"report number {n}.md", "# Pump test\n\n" + "The llama pump ran for a week. " * 30, BEN)
        for user, asked, there in ((ANN, None, 10), (BEN, None, 10), (BEN, 20, 20), (BEN, 50, 20)):
            out = await call("search_user_docs", user, query="zebra llama", mode="files", **({"top_k": asked} if asked else {}))
            assert len(out["results"]) == there and "Only the best" not in out["note_files"], (user, asked)
            assert all(h["heading"] and h["content"].count("zebra" if user == ANN else "llama") for h in out["results"])
        # Names so long that not all fit: the answer says so.
        found = {"note_files": "", "results": [{"filename": "ü" * 200, "content": "zebra " * 90} for _ in range(20)]}
        documents._fit_files(found)
        assert 3 <= len(found["results"]) < 20 and "of 20 fit" in found["note_files"]
        assert len(tool_result._dumps(found)) <= tool_result.TOOL_RESULT_CHAR_LIMIT
    run(body)


# --- reading in parts ----------------------------------------------------------------------------

def test_the_parts_are_the_whole_text():
    async def body():
        words = "\n\n".join(f"Absatz {n}: die Größe \"x\" beträgt {n} mm.\nZeile zwei \U0001f600." for n in range(900))
        i = await upload("lang.txt", words)
        at, out, parts = 0, "", 0
        while isinstance(at, int):
            got = await read(document_id=i, start=at)
            until = got["next"]["start"] if isinstance(got["next"], dict) else len(words)
            assert got["text"] == words[at:until].rstrip() and until > at
            assert got["read"].startswith(f"characters {at} to {until} of {len(words)}")
            assert (f"{at} characters before" in got["not_read"]) == bool(at)
            assert (f"{len(words) - until} characters after" in got["not_read"]) == (until < len(words))
            out, parts = out + words[at:until], parts + 1
            at = until if isinstance(got["next"], dict) else None
        assert out == words and 5 < parts < 25 and "end of the document" in got["next"]
        assert "text ends at character" in (await read(document_id=i, start=10**9))["reason"]
        assert "must be a number" in (await read(document_id=i, start="x"))["error"]
        assert (await read(document_id=i, start="12"))["text"] == (await read(document_id=i, start=12))["text"]
        assert "pages of this file are not known" in (await read(document_id=i, page=2))["reason"]
    run(body)


def test_reading_a_page_and_a_text_without_breaks():
    async def body():
        i = await upload("a.pdf", pdf(*(text(72, 700, f"Words of page {n}.") for n in range(1, 6))))
        got = await read(document_id=i, page=4)
        assert got["text"] == "[page 4]\nWords of page 4.\n\n[page 5]\nWords of page 5." and "page 4 to 5 of 5" in got["read"]
        assert "it has 5 pages" in (await read(document_id=i, page=9))["reason"]
        i = await upload("b.txt", "x" * 50_000)
        got = await read(document_id=i)
        assert got["next"]["start"] == len(got["text"]) > 5000
        i = await upload("c.csv", "name,code\nzebra pump,LP-1\nTris base,LP-2\n")
        got = await read(document_id=i)
        assert "zebra pump | LP-1" in got["text"] and "run_python" in got["note_spreadsheets"]
        i = await upload("d.eml", "From: a@example.org\nSubject: zebra\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=B\n\n"
                                  "--B\nContent-Type: text/plain\n\nhello\n--B\nContent-Type: application/pdf; name=x.pdf\n"
                                  "Content-Disposition: attachment; filename=x.pdf\n\nzz\n--B--\n")
        assert "1 attachment" in (await read(document_id=i))["note"] and "attachments" in (await exact("hello"))["not_covered"]
        assert "could not be read" in (await read(document_id=await upload("e.pdf", b"%PDF-1.7 no")))["reason"]
        assert "documents the user uploaded" in (await call("source", refs=[{"doi": "10.1/x"}], mode="text"))["error"]
    run(body)


def test_parts_of_many_small_pages_fit():
    doc_ = Parsed("ok", [Block('ü"', page=n) for n in range(1, 3000)])
    for room in (300, 6000):
        at = 0
        for _ in range(3):
            words, end = R.part(doc_, at, room)
            assert len(json.dumps(words)) <= room + 2 and end > at
            at = end


# --- who may ---------------------------------------------------------------------------------------

def test_another_users_document_looks_like_none():
    async def body():
        bens = await upload("ben.txt", "zebra QX-77 of ben", BEN)
        await upload("ann.txt", "zebra LP-1", ANN)
        gone = await upload("gone.txt", "zebra QX-77", ANN)
        assert await DA.delete(ANN, gone)
        never = doc(0xabc)
        for mode in ("passages", "files", "exact"):
            out = await call("search_user_docs", query="QX-77", mode=mode)
            assert bens not in json.dumps(out) and gone not in json.dumps(out) and "ben" not in json.dumps(out)
            told = [json.dumps(await call("search_user_docs", query="QX-77", mode=mode, document_id=i)) for i in (bens, gone, never)]
            assert len(set(told)) == 1 and "error" in told[0]
        assert (await exact("QX-77"))["searched"] == 1
        told = [json.dumps(await read(document_id=i)).replace(i, "") for i in (bens, gone, never)]
        assert len(set(told)) == 1 and "no uploaded document" in told[0]
        # The same work, so that the time of an answer says nothing either.
        real, asked = DA._one_point, []
        with patch.object(DA, "_one_point", lambda u, i: asked.append(i) or real(u, i)):
            for i in (bens, gone, never):
                await read(document_id=i)
        assert asked == [bens, gone, never]
        assert (await exact("QX-77", BEN))["results"][0]["document_id"] == bens
    run(body)


def test_many_users():
    async def body():
        users = [f"u{n}" for n in range(20, 32)]
        ids = {u: [await upload(f"{u}-{n}.txt", f"zebra QX-77 secret of {u}", u) for n in range(3)] for u in users}
        for u in users:
            for out in (await exact("QX-77", u), await call("search_user_docs", u, query="zebra QX-77", mode="files")):
                assert {h["document_id"] for h in out["results"]} == set(ids[u])
                assert all(f"of {u}" in json.dumps(h) for h in out["results"])
    run(body)


def test_withheld_is_named_and_says_nothing_about_the_text():
    async def body():
        t.use_check()
        closed = await upload("closed.txt", "zebra QX-77 plans", ANN)
        await upload("open.txt", "zebra QX-77", ANN)
        assert (await exact("QX-77"))["documents_with_it"] == 2
        first = await read(document_id=closed)
        assert "plans" in first["text"]
        withhold_ext.WITHHELD.add(closed)       # between two calls
        hit, miss = await exact("QX-77"), await exact("not there")
        assert hit["documents_with_it"] == 1 and "plans" not in json.dumps(hit)
        for out in (hit, miss):
            assert out["withheld"] == [{"document_id": closed, "filename": "closed.txt"}] and DA.WITHHELD in out["note_withheld"]
        out = await call("search_user_docs", query="zebra plans", mode="files")
        assert [h["filename"] for h in out["results"]] == ["open.txt"] and out["withheld"][0]["document_id"] == closed
        for mode in ("passages", "files", "exact"):
            out = await call("search_user_docs", query="plans", mode=mode, document_id=closed)
            assert out["error"] == DA.WITHHELD and out["withheld"] is True
        out = await read(document_id=closed)
        assert out["outcome"] == "withheld" and out["filename"] == "closed.txt" and "text" not in out
    run(body)


def test_deleted_while_it_is_searched():
    async def body():
        i = await upload("a.txt", "zebra QX-77", ANN)
        real = DS.search_texts

        async def slow(*args):
            out = await real(*args)
            await DA.delete(ANN, i)
            return out
        with patch.object(DS, "search_texts", slow):
            out = await exact("QX-77")
        assert not out["results"] and out["searched"] == 0 and "a.txt" not in json.dumps(out)
    run(body)


def test_withheld_while_it_is_searched():
    async def body():
        t.use_check()
        hit = await upload("hit.txt", "zebra QX-77 plans", ANN)
        miss = await upload("miss.txt", "zebra", ANN)
        real = DS.search_texts

        async def slow(*args):
            out = await real(*args)
            withhold_ext.WITHHELD.update((hit, miss))
            return out
        for only in ({}, {"document_id": hit}):
            withhold_ext.WITHHELD.clear()
            with patch.object(DS, "search_texts", slow):
                out = await exact("QX-77", **only)
            assert (out["results"], out["searched"], out["places_in_all"]) == ([], 0, 0) and "plans" not in json.dumps(out)
            # Both, so that the list does not say which one has the phrase.
            assert {w["document_id"] for w in out["withheld"]} == ({hit} if only else {hit, miss})
    run(body)


# --- how the model gets there ------------------------------------------------------------------------

def test_the_tool_is_found_by_what_people_ask():
    from mcp.context import current_unlocked_tools
    from mcp.tools.tool_search import tool_search
    token = current_unlocked_tools.set(set())
    try:
        for query in ("which of my files are about a topic", "find an exact phrase in my documents",
                      "search uploaded documents for a part number", "grep uploaded files", "keyword search in documents"):
            names = [m["name"] for m in asyncio.run(tool_search(query))["matches"]]
            assert "search_user_docs" in names, (query, names)
    finally:
        current_unlocked_tools.reset(token)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
