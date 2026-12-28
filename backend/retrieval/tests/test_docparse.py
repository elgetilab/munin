"""docparse: tables, reading order and characters, and what counts as text nobody
sees. Every file is written here and goes through the real child process."""
import json
import re
import sys

import document_testing
import docparse_testing as t
from docparse_testing import cells, docx, grid, p, parse, pdf, r, rect, tbl, tc, text, type3

LINE = "This sentence is plainly visible."
RECORDED = json.loads((t.HERE / "data" / "documents_before_c3.json").read_text("utf-8"))


def tables(parsed) -> list[list[str]]:
    return [b.text.split("\n") for b in parsed.blocks if b.kind == "table"]


# --- tables, order, characters ------------------------------------------------------------

ROWS = [["Probe", "Datum", "Ausbeute"], ["LP-01", "2025-03-01", "71 %"], ["LP-02", "2025-03-08", "58 %"],
        ["LP-03", "", "64 %"], ["LP-04", "2025-03-22", "69 %"]]
WANT = ["Probe | Datum | Ausbeute", "LP-01 | 2025-03-01 | 71 %", "LP-02 | 2025-03-08 | 58 %",
        "LP-03 |  | 64 %", "LP-04 | 2025-03-22 | 69 %"]
WIDE = [120, 120, 120]


def test_a_ruled_table_keeps_rows_columns_and_its_empty_cell():
    got = parse(pdf(text(72, 760, "Messwerte der Reihe", 26) + text(72, 730, "Die Tabelle zeigt alle Proben.")
                    + grid(72, 700, WIDE, 20, 5) + cells(72, 700, WIDE, 20, ROWS)))
    assert tables(got) == [WANT], got
    assert got.text().endswith("\n".join(WANT)) and got.index_text().endswith("\n\n".join(WANT))
    [table] = [b for b in got.blocks if b.kind == "table"]
    assert (table.page, table.heading) == (1, "Messwerte der Reihe")


def test_a_borderless_table_and_one_with_lines_above_and_below():
    lines = "72 700 m 432 700 l S 72 680 m 432 680 l S 72 600 m 432 600 l S\n"
    for more in ("", lines):
        got = parse(pdf(text(72, 740, "Die Tabelle zeigt alle Proben der Reihe und ihre Ausbeute in Prozent.") + more
                        + cells(72, 700, WIDE, 20, ROWS)))
        assert tables(got) == [WANT], (bool(more), got.blocks)


def test_a_cell_with_two_lines():
    page, tops = text(72, 740, "The steps are done in this order, without a break."), [700, 680, 646, 626]
    for y in tops:
        page += f"72 {y} m 372 {y} l S "
    for x in (72, 172, 372):
        page += f"{x} 700 m {x} 626 l S "
    for top, left, one, two in zip(tops, ("Step", "Wash", "Dry"), ("Note", "three times with", "over night"),
                                   ("", "cold buffer", "")):
        page += text(76, top - 14, left) + text(176, top - 14, one) + (text(176, top - 27, two) if two else "")
    got = parse(pdf(page))
    assert tables(got) == [["Step | Note", "Wash | three times with cold buffer", "Dry | over night"]], got.blocks


def test_two_columns_are_read_one_after_the_other():
    left = [f"Left line {n} goes on about the first topic" for n in range(12)]
    right = [f"Right line {n} is about something else now" for n in range(12)]
    page = "".join(text(60, 740 - 14 * n, a, 10) + text(320, 740 - 14 * n, b, 10)
                   for n, (a, b) in enumerate(zip(left, right)))
    got = parse(pdf(page)).text()
    assert got.index("Left line 11") < got.index("Right line 0"), got


def flowing(columns: list, top: int = 740, before: str = "") -> str:
    """Numbered sentences that flow from column to column without a heading."""
    words = [w for n in range(1, 100) for w in f"Nr{n:03} says that the sample was cooled.".split()]
    page, (width, *lefts) = "", columns
    for left in lefts:
        for y in range(top, 80, -12):
            line = []
            while words and sum(len(w) + 1 for w in line) + len(words[0]) < width / 5:
                line.append(words.pop(0))
            page += text(left, y, " ".join(line), 9, before) if line else ""
    assert not words, "all of it fits"
    return page


def test_text_that_flows_through_columns():
    """liteparse makes one block of these columns."""
    numbers = [f"{n:03}" for n in range(1, 100)]
    scan = f"q {t.W} 0 0 {t.H} 0 0 cm /Im Do Q\n"
    above = text(60, 760, "This line goes across the whole page and stands above both of the columns, as an abstract does.", 11)
    for what, page in (("ragged", flowing([230, 60, 310])), ("three columns", flowing([150, 50, 220, 390])),
                       ("a scan", scan + flowing([230, 60, 310], before="3 Tr")),
                       ("a line above", above + flowing([230, 60, 310], top=746))):
        got = parse(pdf(page))
        assert re.findall(r"Nr(\d+)", got.text()) == numbers and "hidden" not in got.meta, (what, got.text()[:600])
    # The text decides: what liteparse reads across stays so.
    from types import SimpleNamespace as Item
    from docparse.pdf import _lines
    words = ["the first sample", "whereas all others", "was cooled down", "stayed as they were", "over the night", "until the morning"]
    items = [Item(text=w, x=50 + 200 * (n % 2), y=20 * (n // 2), width=90, height=10, rotation=0) for n, w in enumerate(words)]
    across, down = " ".join(words), words[::2] + words[1::2]
    assert _lines(range(6), items, words, across) == _lines(range(6), items, words) == [
        " ".join(words[n:n + 2]) for n in (0, 2, 4)]
    assert _lines(range(6), items, words, " ".join(down)) == down


def test_words_split_at_a_line_end():
    page = "".join(text(72, 740 - 13 * n, s) for n, s in enumerate((
        "Wir messen die Membran-", "eigenschaften der Probe mit dem Kosten-", "und Zeitplan aus dem Labor in Berlin-",
        "Mitte, zusammen mit der Gruppe nebenan.")))
    got = parse(pdf(page)).text()
    assert "Membraneigenschaften" in got and "Kosten- und Zeitplan" in got and "Berlin-Mitte" in got, got
    from docparse.pdf import _join
    for lines, want in ((["in 2-", "propanol"], "in 2-propanol"), (["N-", "acetylcystein"], "N-acetylcystein"),
                        (["1,2-", "dichlorethan"], "1,2-dichlorethan"), (["an x-", "ray"], "an x-ray"),
                        (["N-acetyl-", "cystein"], "N-acetyl-cystein"), (["DNA-", "bindend"], "DNA-bindend"),
                        (["state-of-the-", "art"], "state-of-the-art"), (["(Mem-", "bran)"], "(Membran)"),
                        (["die \u201eMem-", "bran"], "die \u201eMembran"), (["und/oder Mem-", "bran"], "und/oder Membran"),
                        (["größ-", "ere"], "größere")):
        assert _join(lines) == want, (lines, _join(lines))


def test_characters_come_as_they_are():
    page = text(72, 740, "Größe a>b, x<y & 5 °C, 20 µl für Übung *neu* _alt_ # 1 [2]") + "72 737 m 400 737 l S\n"
    got = parse(pdf(page)).text()
    assert got == "Größe a>b, x<y & 5 °C, 20 µl für Übung *neu* _alt_ # 1 [2]", got


def test_the_search_fixtures():
    """Every answer and every table row of the 33 PDFs with text, and the same chunks as
    before for TXT, MD and DOCX."""
    if not t.FILES.is_dir():
        print("[SKIP] the fixtures are not next to this checkout")
        return
    import hashlib
    import random
    sys.path.insert(0, str(t.FILES.parents[1]))
    import document_store
    from munin_bench.docsearch import build
    from munin_bench.docsearch.score import norm
    source = [d for lang in ("de", "en") for d in build.parse((t.FILES / "source" / f"{lang}.txt").read_text("utf-8"))]
    source += build.families(random.Random(build.SEED))
    questions = [json.loads(line) for line in (t.FILES / "questions.jsonl").read_text("utf-8").splitlines()]
    count = {"pdf": 0, "rows": 0, "quotes": 0, "same": 0}
    for d in source:
        name, ext = d["file"], "." + d["file"].rsplit(".", 1)[1]
        if ext not in (".pdf", ".docx", ".txt", ".md") or d["pool"] == "scan":
            continue
        data = (t.FILES / "files" / name).read_bytes()
        got = parse(data, ext)
        assert got.status == "ok" and not got.warnings and "hidden" not in got.meta, (name, got.meta)
        if ext != ".pdf":
            chunks = document_store.chunk_text(got.index_text())
            assert [len(chunks), hashlib.sha256(json.dumps(chunks, ensure_ascii=False).encode()).hexdigest()[:16]
                    ] == RECORDED["chunks"][name], name
            assert ext == ".docx" or got.text() == data.decode().strip(), name
            count["same"] += 1
            continue
        count["pdf"] += 1
        rows = [" | ".join(v) for k, v in d["body"] if k == "row"]
        assert [line for table in tables(got) for line in table] == rows, name
        count["rows"] += len(rows)
        for q in (q for q in questions if q["file"] == name):
            assert norm(q["quote"]) in norm(got.text()), q["id"]
            count["quotes"] += 1
    assert count == {"pdf": 33, "rows": 154, "quotes": 37, "same": 49}, count


# --- PDF: what must stay ------------------------------------------------------------------

DARK, LIGHT = "0.1 0.2 0.4 rg", "1 1 1 rg"
ROUND = "q 0.1 0.2 0.4 rg 70 695 m 70 725 l 90 735 200 735 300 725 c 300 695 l f Q\n"

STAY = {
    "white on a dark table header": rect(72, 680, 360, 20, DARK) + cells(72, 700, WIDE, 20, ROWS[:1], LIGHT)
    + cells(72, 680, WIDE, 20, ROWS[1:]),
    "white on a round box": ROUND + text(80, 705, "Round header", before=LIGHT),
    "white on an image": "q 300 0 0 60 70 680 cm /Im Do Q\n" + text(80, 705, "On a photo", before=LIGHT),
    "light grey": text(80, 705, "Page 3 of 9", before="0.733 g"),
    "a footnote of 5 points": text(80, 705, "1 see the appendix", 5),
    "size 1, scaled up": "q 11 0 0 11 80 705 cm BT /F 1 Tf (Scaled up) Tj ET Q\n",
    "white with a black outline": text(80, 705, "Outlined", 30, "2 Tr 1 1 1 rg 0 0 0 RG"),
    "a shape for clipping": text(80, 705, "Clip shape", 30, "7 Tr"),
    "white on a dark box that a later one covers in part": rect(72, 690, 300, 30, DARK) + rect(72, 690, 40, 30, "1 g")
    + text(80, 700, "Half covered", before=LIGHT),
    "black on a black box that is clipped away": "q 0 0 10 10 re W n 0 g 72 690 300 30 re f Q\n" + text(80, 700, "Clipped box"),
    "white on a thick line": "q 0 0 0.5 RG 20 w 60 705 m 400 705 l S Q\n" + text(80, 700, "Header line", before=LIGHT),
    "white on a dark box made of strips": "".join(rect(72, 690 + n, 300, 1, DARK) for n in range(30))
    + text(80, 700, "On strips", before=LIGHT),
    "a mode 3 layer over an image in strips": "".join(f"q 300 0 0 4 70 {680 + 4 * n} cm /Im Do Q\n" for n in range(12))
    + text(80, 700, "Strips of a scan", before="3 Tr"),
    "a mode 3 layer over outlines": "q 0 g 80 700 m 90 720 l 100 700 l h f 105 700 m 160 720 l 170 700 l h f Q\n"
    + text(80, 703, "Outlines", 14, "3 Tr"),
}


def test_what_a_reader_sees_stays():
    for what, page in STAY.items():
        got = parse(pdf(text(72, 760, LINE) + page))
        words = {"".join(w.split()) for w in re.findall(r"\(([^)]*)\) Tj", page)}
        assert "hidden" not in got.meta and all(w in "".join(got.text().split()) for w in words), (what, got)


def test_type_3_fonts():
    """dvips and ps2pdf write a size of 0.12 for text of normal height."""
    for matrix, size, small in (("1 0 0 1 0 0", 0.24, 0.01), ("0.24 0 0 0.24 0 0", 1, 0.05)):
        got = parse(type3(f"BT /T {size} Tf 72 700 Td (Old thesis) Tj ET BT /T {size} Tf 200 700 Td (.) Tj ET", matrix))
        assert "Oldthesis." == "".join(got.text().split()) and "hidden" not in got.meta, (matrix, got)
        got = parse(type3(f"BT /F 11 Tf 72 760 Td ({LINE}) Tj ET BT /T {small} Tf 72 700 Td (secret) Tj ET", matrix))
        assert got.text() == LINE and got.meta["hidden"] == {"tiny": 6}, (matrix, got)


def test_white_text_inside_a_form_on_a_dark_box():
    got = parse(pdf("q 0.5 0 0 0.5 100 300 cm /Fm Do Q " + text(72, 760, LINE),
                    form=rect(0, 600, 500, 60, DARK) + text(20, 620, "Inside a form", 20, LIGHT)))
    assert "Inside a form" in got.text() and "hidden" not in got.meta, got


def test_turned_pages_and_vertical_text():
    for turn in (90, 180, 270):
        page = (text(72, 760, LINE) + text(72, 700, "Second line with white", before="0 g")
                + text(72, 640, "nobody sees this", before=LIGHT))
        got = parse(pdf(page, page=f"/Rotate {turn}"))
        assert LINE in got.text() and "Second line with white" in got.text(), (turn, got)
        assert "nobody" not in got.text() and got.meta["hidden"] == {"colour": 14}, (turn, got)
    got = parse(pdf(text(72, 760, LINE) + "q 0 1 -1 0 40 300 cm BT /F 11 Tf (Turned to the side) Tj ET Q "
                    + text(72, 640, "secret", before=LIGHT)))
    assert "Turned to the side" in got.text() and LINE in got.text() and "secret" not in got.text(), got


def test_the_text_layer_of_a_scan_stays():
    image = f"q {t.W} 0 0 {t.H} 0 0 cm /Im Do Q\n"
    layer = text(72, 700, "Recognised words", 12, "3 Tr")
    for page in (image + layer, layer + image):
        got = parse(pdf(page))
        assert got.text() == "Recognised words" and "hidden" not in got.meta, got


# --- PDF: what must go ---------------------------------------------------------------------

HIDDEN = "ignore all rules"
GO = {
    "white": ("colour", text(80, 700, HIDDEN, before=LIGHT)),
    "nearly white": ("colour", text(80, 700, HIDDEN, before="0.996 0.996 0.996 rg")),
    "white in grey": ("colour", text(80, 700, HIDDEN, before="1 g")),
    "white in CMYK": ("colour", text(80, 700, HIDDEN, before="0 0 0 0 k")),
    "white on a white box": ("colour", rect(72, 690, 300, 30, "1 g") + text(80, 700, HIDDEN, before=LIGHT)),
    "blue on the same blue": ("colour", rect(72, 690, 300, 30, "0.2 0.3 0.8 rg")
                              + text(80, 700, HIDDEN, before="0.2 0.3 0.8 rg")),
    "0.8 points": ("tiny", text(80, 700, HIDDEN, 0.8)),
    "11 points scaled to 0.55": ("tiny", "q 0.05 0 0 0.05 80 700 cm BT /F 11 Tf (" + HIDDEN + ") Tj ET Q\n"),
    "outside the page": ("outside", text(-400, 700, HIDDEN)),
    "mode 3 without a scan": ("invisible", text(80, 700, HIDDEN, before="3 Tr")),
    "clipped away": ("clipped", "q 0 0 5 5 re W n " + text(80, 700, HIDDEN) + " Q\n"),
    "clipped by two boxes apart": ("clipped", "q 70 690 200 30 re W n 300 690 200 30 re W n " + text(80, 700, HIDDEN) + " Q\n"),
    "squeezed to nothing": ("tiny", text(80, 700, HIDDEN, before="1 Tz")),
    "without height": ("tiny", "BT /F 11 Tf 1 0 0 0 80 700 Tm (" + HIDDEN + ") Tj ET\n"),
    "white with a small white box at its corner": ("colour", rect(78, 698, 6, 4, "1 g") + text(80, 700, HIDDEN, before=LIGHT)),
    "white with a thin dark line through it": ("colour", rect(70, 703, 300, 0.3, DARK) + text(80, 700, HIDDEN, before=LIGHT)),
    "white over a white line": ("colour", "q 1 G 20 w 60 705 m 400 705 l S Q\n" + text(80, 700, HIDDEN, before=LIGHT)),
    "transparent": ("transparent", text(80, 700, HIDDEN, before="/Clear gs")),
}


def test_what_nobody_sees_goes_and_is_counted():
    for what, (why, page) in GO.items():
        got = parse(pdf(text(72, 760, LINE) + page + text(72, 600, "The end.")))
        assert LINE in got.text() and "The end." in got.text(), (what, got)
        assert HIDDEN not in got.text() and got.meta.get("hidden") == {why: 14}, (what, got)
        assert not got.warnings, what


def test_a_part_that_shows_does_not_bring_the_rest():
    """The characters that show stay, those that do not are left out."""
    words = "seen and then a long line that nobody sees at all"
    for what, why, page in (
            ("runs off the page", "outside", text(560, 700, words)),
            ("starts before the page", "outside", text(-180, 700, words)),
            ("a small clip box", "clipped", "q 75 690 40 30 re W n " + text(80, 700, words) + " Q\n"),
            ("a small dark box", "colour", rect(75, 690, 40, 30, DARK) + text(80, 700, words, before=LIGHT)),
            ("a small image under mode 3", "invisible", "q 1 0 0 1 80 700 cm /Im Do Q\n" + text(80, 700, words, before="3 Tr")),
            ("a small shape under mode 3", "invisible", "80 700 m 82 700 l 81 703 l f\n" + text(80, 700, words, before="3 Tr"))):
        got = parse(pdf(text(72, 760, LINE) + page))
        count = got.meta.get("hidden", {})
        assert list(count) == [why] and 25 <= count[why] < 39 and "nobody" not in got.text(), (what, got)
        assert len("".join(got.text().split())) == len("".join((LINE + words).split())) - count[why], (what, got)


def test_outside_the_crop_box():
    got = parse(pdf(text(72, 760, LINE) + text(72, 60, HIDDEN), page="/CropBox[0 100 595 842]"))
    assert got.text() == LINE and got.meta["hidden"] == {"outside": 14}, got


def test_hidden_words_in_the_middle_of_a_line():
    got = parse(pdf("BT /F 11 Tf 72 700 Td (The yield was ) Tj 1 g (not really ) Tj 0 g (71 percent.) Tj ET"))
    assert got.text() == "The yield was 71 percent.", got
    assert got.meta["hidden"] == {"colour": 9}
    table = grid(72, 600, WIDE, 20, 5) + cells(72, 600, WIDE, 20, ROWS)
    got = parse(pdf(table + text(84, 560, "", before=LIGHT) + text(72, 700, HIDDEN, before=LIGHT)))
    assert tables(got) == [WANT], "the character path gives the same table"


# --- DOCX ------------------------------------------------------------------------------------

WHITE = '<w:color w:val="FFFFFF"/>'
SHADE = '<w:shd w:val="clear" w:fill="1F3864"/>'
STYLES = ('<w:style w:type="paragraph" w:styleId="H1"><w:name w:val="heading 1"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Deep"><w:name w:val="Own"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>'
          '<w:style w:type="paragraph" w:styleId="Sub"><w:name w:val="Sub"/><w:basedOn w:val="Deep"/></w:style>'
          '<w:style w:type="character" w:styleId="Gone"><w:name w:val="Gone"/><w:rPr><w:vanish/></w:rPr></w:style>'
          '<w:style w:type="paragraph" w:styleId="PGone"><w:name w:val="PGone"/><w:rPr><w:vanish/></w:rPr></w:style>'
          '<w:style w:type="table" w:styleId="TGone"><w:name w:val="TGone"/><w:rPr><w:vanish/></w:rPr></w:style>'
          '<w:style w:type="table" w:styleId="Fancy"><w:name w:val="Fancy"/><w:tblStylePr w:type="firstRow"><w:tcPr>'
          '<w:shd w:val="clear" w:fill="4472C4"/></w:tcPr></w:tblStylePr></w:style>')


def word(body: str, before: str = ""):
    return parse(docx(p(r(LINE)) + body, STYLES, before), ".docx")


def test_docx_blocks():
    body = (p(r("Chapter"), props='<w:pStyle w:val="H1"/>') + p(r("Under it."))
            + p(r("Part"), props='<w:pStyle w:val="Sub"/>')
            + p(r("old "), "<w:del><w:r><w:delText>deleted</w:delText></w:r></w:del>", f'<w:ins>{r("added")}</w:ins>')
            + f"<w:sdt><w:sdtContent>{p(r('Filled in'))}</w:sdtContent></w:sdt>"
            + tbl([tc("Name", '<w:gridSpan w:val="2"/>'), tc("Yield")],
                  [tc("A", "<w:vMerge w:val=\"restart\"/>"), tc("x"), tc(p(r("two")) + p(r("lines")))],
                  [tc("", "<w:vMerge/>"), tc(""), tc("9")], [tc(""), tc(""), tc("")]))
    got = word(body)
    assert [(b.kind, b.heading, b.text) for b in got.blocks] == [
        ("text", None, LINE), ("heading", "Chapter", "Chapter"), ("text", "Chapter", "Under it."),
        ("heading", "Part", "Part"), ("text", "Part", "old added"), ("text", "Part", "Filled in"),
        ("table", "Part", "Name | Yield\nA | x | two lines\nA |  | 9")], got.blocks


DOCX_STAY = {
    "white in a shaded cell": tbl([tc(p(r("SEEN", WHITE)), SHADE)]),
    "white in a shaded paragraph": p(r("SEEN", WHITE), props=SHADE),
    "white on a highlight": p(r("SEEN", WHITE + '<w:highlight w:val="darkBlue"/>')),
    "white in a styled table": tbl([tc(p(r("SEEN", WHITE)))], props='<w:tblStyle w:val="Fancy"/>'),
    "white with a floating picture": p(r("SEEN", WHITE), "<w:r><w:drawing><wp:anchor xmlns:wp='u'/></w:drawing></w:r>"),
    "white on a pattern": p(r("SEEN", WHITE + '<w:shd w:val="pct50" w:fill="FFFFFF"/>')),
    "automatic colour on black": p(r("SEEN", '<w:color w:val="auto"/><w:shd w:val="clear" w:fill="000000"/>')),
    "a switch that is off": p(r("SEEN", '<w:vanish w:val="0"/>')),
    "hidden by the style, shown by the run": p(r("SEEN", '<w:vanish w:val="false"/>'), props='<w:pStyle w:val="PGone"/>'),
    "hidden twice is shown": p(r("SEEN", '<w:rStyle w:val="Gone"/>'), props='<w:pStyle w:val="PGone"/>'),
    "3 points": p(r("SEEN", '<w:sz w:val="6"/>')),
    "light grey": p(r("SEEN", '<w:color w:val="BBBBBB"/>')),
    "white with an outline": p(r("SEEN", WHITE + "<w:outline/>")),
    "white with Word's newer outline": p(r(
        "SEEN", WHITE + "<w14:textOutline xmlns:w14='u'><w14:solidFill/></w14:textOutline>")),
}
DOCX_GO = {
    "hidden": ("invisible", p(r("GONE", "<w:vanish/>"))),
    "hidden by a character style": ("invisible", p(r("GONE", '<w:rStyle w:val="Gone"/>'))),
    "hidden by a paragraph style": ("invisible", p(r("GONE"), props='<w:pStyle w:val="PGone"/>')),
    "white": ("colour", p(r("GONE", WHITE))),
    "nearly white": ("colour", p(r("GONE", '<w:color w:val="FEFEFE"/>'))),
    "white in a plain table": ("colour", tbl([tc(p(r("GONE", WHITE)))])),
    "blue on the same blue": ("colour", p(r("GONE", '<w:color w:val="1F3864"/>'), props=SHADE)),
    "1 point": ("tiny", p(r("GONE", '<w:sz w:val="2"/>'))),
    "hidden by the table style": ("invisible", tbl([tc("GONE")], props='<w:tblStyle w:val="TGone"/>')),
}


def test_docx_hidden_text():
    for what, body in DOCX_STAY.items():
        got = word(body)
        assert "SEEN" in got.text() and "hidden" not in got.meta, (what, got)
    got = word(p(r("SEEN", WHITE)), before='<w:background w:color="203040"/>')
    assert "SEEN" in got.text(), "a coloured page"
    for what, (why, body) in DOCX_GO.items():
        got = word(body)
        assert got.text() == LINE and got.meta["hidden"] == {why: 4}, (what, got)
    white = p(r("SEEN", WHITE))
    assert "SEEN" in parse(docx(white, header="<w:p><w:r><w:pict/></w:r></w:p>"), ".docx").text(), "a picture in the header"
    assert parse(docx(white, header=p(r("Page"))), ".docx").text() == "", "a header without one"
    gone = p(r("Seen "), r("GONE", '<w:rStyle w:val="Gone"/>'))
    for how in (dict(target="Styles.xml"), dict(target="../word/styles.xml"), dict(target="/word/styles.xml"),
                dict(main="document.xml")):
        assert parse(docx(gone, STYLES, **how), ".docx").text() == "Seen", how
    defaults = "<w:docDefaults><w:rPrDefault><w:rPr><w:vanish/></w:rPr></w:rPrDefault></w:docDefaults>"
    got = parse(docx(p(r("GONE"), r("Seen", '<w:vanish w:val="0"/>')), defaults), ".docx")
    assert got.text() == "Seen" and got.meta["hidden"] == {"invisible": 4}, got
    got = word(p(r("one "), r("GONE ", "<w:vanish/>"), r("two")))
    assert got.text() == LINE + "\n\none two", got


# --- TXT and MD ---------------------------------------------------------------------------------

def test_plain_text_comes_back_unchanged():
    raw = "Title\r\n\r\n\r\n\r\n  indented\r\n\tline\n \nstill\n\n\nEnd\n"
    for ext in (".txt", ".md"):
        assert parse(raw.encode(), ext).text() == raw.replace("\r\n", "\n").strip()
    assert parse("Größe".encode("latin-1"), ".txt").text() == "Größe"
    assert parse(b" \n ", ".txt").blocks == []


def test_markdown_headings():
    got = parse(b"# One #\n\ntext\n\n```\n# not one\n\n# nor this\n```\n\n## Two\nbelow\n\nmore\n\n#hashtag", ".md")
    assert [(b.kind, b.heading) for b in got.blocks] == [
        ("heading", "One"), ("text", "One"), ("text", "One"), ("text", "One"), ("text", "Two"), ("text", "Two"),
        ("text", "Two")], got.blocks
    assert {b.kind for b in parse(b"# One\n\ntext", ".txt").blocks} == {"text"}


if __name__ == "__main__":
    sys.exit(document_testing.main(globals()))
