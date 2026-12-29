"""Spreadsheets: which rows go into the search, what a cell shows, what is hidden, files that
are not what they say, the passages, and that they stay data files for prompt and web UI."""
import asyncio
import base64
import contextlib
import io
import sys
import time
import zipfile
import zlib
from unittest.mock import patch

import document_testing as t
import docparse_testing as d
from document_testing import ANN, DA, DS
from docparse_testing import parse

import doc_chunks  # noqa: E402
import doc_index  # noqa: E402
import docparse  # noqa: E402
from docparse import numfmt, rows, sheets  # noqa: E402
from docparse.rows import letters  # noqa: E402
from mcp.context import current_user_email  # noqa: E402
from mcp.tools import documents, source  # noqa: E402

OLD, NEW = doc_index.INDEXES["bge-base"], doc_index.INDEXES["granite-107m"]
NOW = float("inf")

# A small file that Excel 97 could have written: sheet "Stock" with a date, a percentage, cells merged
# downwards, a hidden column and row, white and tiny text, also as a part of a cell, and a very hidden sheet. Made with xlwt.
XLS = zlib.decompress(base64.b85decode(
    'c-rk)O=wd=5T1Q`@8zdSll}><P(s1KT1#s^c&Vw@S_F-'
    '?5fu?MO`ayENhGG03Szb9D2SdEF9kh#se17TtJs?dp+ygZAhe1nPlAGnwsCgezL3NeTBy~^o3OLHGvChc&d&biO-'
    ')uzk3OoKfg;)g7MRc4LCupfOm?H<0n}%+ylCV$Oj(mw71?dLkg5XDU2m*>4f%S{fCLZa3FH8uFdc`p;7=wr?+Vf`8bgrrF|;!oV^4xRn98A+##Ko'
    '?M7)al1Hz6I?;y!F;_Zl?X2)RC=WpCD;`pf4K)Q0|44zP%4<u=Y8hFj)_|kQzV-'
    '?t$iU#}tZG|0{%@iwTs(RrT3>D*2fude^!d<|4>edokir3w64;%pDaC1D~JcKljCRGIe$a(?38;8m(uPI+yIRljcER<UpklPlJ+i`JA$sMREmfw_'
    'QfMLj<WPImkzy)U%u2CS6PKII`+>&0rM<g6vpsTaD>(DGrpbRMC;j~*j9}Q_(@DIfMv=qizXG9Cdv@n|8mkfsSe%k9lyrr$BrKMHT%Uea>h5@MC^'
    'rn)7&Rk_M5>0EU>(mnIRP@xqX$>0$LcxB`mBWOR{R8ntE!Zp&hy-I=$}1Fl#?5cDLK#lSi4*7CXn8K8X=w-FqIA-F3Qk%Voj*?GVQ^Eqf=(e1`g-'
    '>Mx3~NIdVD8HGEBEC-(w8caUVh!F7p=7i`ZVq-;FXi-OwPF6OuXs?%YPQu$lN3>SZmJ>xfq)2J`hjHKMR*gfLf0yB_;(BYNlCkXPP_<;>TEPwO+E'
    'eVed6);)8fdhES#6dG{V!!%9?BhbW}*zH@Kp81TNiPQTd@!H=`a+~C#vCEJZ4-YrY@#6!jg1BDe-eS3$Bz&jWELgJ$Ta5frXp508yTCKD#l89h$H'
    'woPDp02+^vwaXrDJ5olnI*>^;l?ABAX6jQ(sL*;4MY?m*_K#m=8x=2(1dVOtaI`USVA(v{fLKJcQA|LieIgAk-'
    '2Fm26;e!WWv6L}S3$o>U2s=?w44d+#l0)Iw3z8d1t}e6>a?D;cFO!>drrt0tLbl1V0+^mmETy9DSRAdB~+DqfHLyUrY@dGj;Le@nfP#9tc!rFB69'
    '^Arp%DSp;~!VFt%k!_6cg`AFH?<t5uAB`in<oLxm8q1&0q8oaaZwoE8|M{hi^AGp`3xPdU<N'))


def cell(value, ref="", style=0) -> str:
    where = f' r="{ref}"' if ref else ""
    if value is None:
        return ""
    if isinstance(value, str):
        return f'<c{where} s="{style}" t="inlineStr"><is><t>{value}</t></is></c>'
    return f'<c{where} s="{style}"><v>{value}</v></c>'


def row(*values, number=None, props="", styles=()) -> str:
    n = number or ""
    where = f' r="{n}"' if n else ""
    return f"<row{where} {props}>" + "".join(
        cell(v, f"{letters(c)}{n}" if n else "", dict(styles).get(c, 0)) if v is not None or not n else ""
        for c, v in enumerate(values, 1)) + "</row>"


def xlsx(*sheets, styles="", more=None) -> bytes:
    """``sheets``: (name, rows[, before the rows, after them, state])."""
    office, out = "x/relationships/", io.BytesIO()
    sheets = [(*s, "", "", "visible")[:5] if len(s) == 2 else s for s in sheets]
    rel = '<Relationship Id="{}" Type="' + office + '{}" Target="{}"/>'
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("_rels/.rels", f"<R>{rel.format('a', 'officeDocument', 'xl/workbook.xml')}</R>")
        z.writestr("xl/_rels/workbook.xml.rels", "<R>" + rel.format("st", "styles", "styles.xml") + "".join(
            rel.format(f"r{n}", "worksheet", f"/xl/s{n}.xml") for n in range(len(sheets))) + "</R>")
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="q"><sheets>' + "".join(
            f'<sheet name="{s[0]}" sheetId="{n}" state="{s[4]}" r:id="r{n}"/>' for n, s in enumerate(sheets))
            + "</sheets></workbook>")
        z.writestr("xl/styles.xml", f"<styleSheet>{styles}</styleSheet>")
        for n, (_, content, before, after, _) in enumerate(sheets):
            z.writestr(f"xl/s{n}.xml", f'<worksheet xmlns="m">{before}<sheetData>{content}</sheetData>{after}</worksheet>')
        for name, content in (more or {}).items():
            z.writestr(name, content)
    return out.getvalue()


def lines(data: bytes) -> list[str]:
    """Read here and not in the child, which has tests of its own below."""
    got = sheets.parse(data, NOW)
    assert got.status == "ok", got.status
    return got.text().replace("\n\n", "\n").split("\n")


# --- which rows -----------------------------------------------------------------------------

def test_rows_with_words_are_taken_with_their_numbers_and_rows_of_numbers_are_not():
    got = lines("name;amount;until\nTris;5;01.02.2026\n7;8;9\nC-038;1;2\nA1;0.5;0.7\n4410-22;3;4\n".encode())
    assert got == ["name | amount | until", "Tris | 5 | 01.02.2026", "C-038 | 1 | 2", "4410-22 | 3 | 4",
                   "[2 more rows are only in the file]"]


def test_what_is_a_number_and_what_are_words():
    for text in ("5", "-1.5", "1,5", "1.234,56", "1e-5", "12 %", "5 mg/ml", "25 g", "10ml", "24.8 °C", "€ 5", "3 Wochen",
                 "NaN", "#REF!", "<0.5", "1 2 3", "NA", "n/a"):
        assert rows.is_number(text) and not rows.is_words(text), text
    for text in ("Tris", "pH", "C-038", "57-88-5", "4410-22", "1:2000", "AB-81905", "5-Fluorouracil", "H2O", "Haus 3", "Na"):
        assert rows.is_words(text), text
    for text in ("2026-02-28", "28.02.2026", "2/28/26", "10:42", "2026-01-01T00:00:01.5Z", "12-Jan-2026", "28.02.2026 10:42", "A1",
                 "H12", "x", "-"):
        assert not rows.is_words(text), text


def test_sodium_is_a_name():
    for ions in ("Mg,K,Ca", "Na,K,Ca"):
        got = sheets.parse(f"Sample,{ions}\nP-001,1,2,3\n".encode(), NOW)
        assert [b.kind for b in got.blocks] == ["header", "table"], ions
    assert lines(b"Element,mass\nNa,22.99\n") == ["Element | mass", "Na | 22.99"]


def test_a_long_export_is_one_passage_and_a_long_list_stays():
    readings = "time,station,value,state\n" + "".join(f"{n},ST-00{n % 3},{n * 0.5},OK\n" for n in range(5000))
    got = lines(readings.encode())
    # 20 rows for each station, no more for the state, and how many are missing.
    assert len(got) == 1 + 3 * rows.REPEATS + 1 and got[-1] == f"[{5000 - 60} more rows are only in the file]"
    small = "who,day,state\n" + "".join(f"Meyer,{n},booked\n" for n in range(rows.SMALL))
    assert len(lines(small.encode())) == 1 + rows.SMALL, "in a short table each row counts"
    numbers = "a,b\n" + "".join(f"{n},{n / 7}\n" for n in range(50_000))
    assert lines(numbers.encode()) == ["a | b", "[50000 rows are only in the file]"]


def test_the_limit_of_a_sheet_and_of_a_file():
    names = "".join(row(f"compound number {n}", n) for n in range(5000))
    got = sheets.parse(xlsx(*[(f"S{n}", row("name", "n") + names) for n in range(3)], ), NOW)
    assert got.warnings == ["text_cut"] and len(got.text()) <= rows.MAX_FILE + 1000
    assert {b.sheet for b in got.blocks} == {"S0", "S1"}
    about = DS._about(got.header(), "a.xlsx")
    assert about == {"reason": "text_cut", "note": "The file is long, so only a part of its rows is searchable."}


def test_a_remark_at_the_end_of_a_long_export_stays():
    # Sample numbers are names, so they fill the limit alone.
    export = "sample,value,remark\n" + "".join(f"P{n},{n / 7:.3f},\n" for n in range(1000, 60_000))
    got = sheets.parse(f"{export}P7,0.1,cuvette scratched\n".encode(), NOW)
    assert got.warnings == ["text_cut"] and len(got.text()) <= rows.MAX_SHEET + 1000
    kept = got.blocks[-1].text.split("\n")
    assert kept[0].startswith("P1000 |") and kept[-2] == "P7 | 0.1 | cuvette scratched"
    # What fits is not touched: the place of sample 2,900 can be asked for.
    places = "sample,place\n" + "".join(f"LP-{n},Freezer 3 box {n % 90}\n" for n in range(3000))
    assert "LP-2900 | Freezer 3 box 20" in lines(places.encode())


def test_titles_headers_and_several_tables():
    got = sheets.parse(xlsx(("Plan", row("Costs 2026") + row() + row(None, "Plan", None, "Real", number=3)
                             + row("Item", "Q1", "Q2", "Q1", number=4) + row("Travel", 1, 2, 3, number=5)
                             + row("Key", "Owner", number=9) + row("S-17", "porter", number=10))), NOW)
    assert [(b.kind, b.text, b.heading, b.cells) for b in got.blocks] == [
        ("text", "Costs 2026", None, "A1:A1"), ("header", "Plan |  | Real\nItem | Q1 | Q2 | Q1", "Costs 2026", "A3:D5"),
        ("table", "Travel | 1 | 2 | 3", "Costs 2026", "A3:D5"),
        ("header", "Key | Owner", None, "A9:B10"), ("table", "S-17 | porter", None, "A9:B10")]
    assert all(b.sheet == "Plan" for b in got.blocks)
    # Lines about the file stand directly above the table.
    got = sheets.parse(b"Device,Reader 200\nDate,2026-01-01\nTime [s],Temp,A1,A2\n1,2,3,4\n", NOW)
    assert [b.text for b in got.blocks if b.kind == "header"] == ["Device | Reader 200", "Time [s] | Temp | A1 | A2"]


def test_a_wide_sheet_names_the_column_of_a_text():
    header = ["Sample", *[f"Gene {n}" for n in range(198)], "Remark"]
    got = lines(xlsx(("M", row(*header) + row("SA1", *[0.5] * 198, "check the vial") + row("SA2", *[0.5] * 198))))
    assert got[0].startswith("Sample | Gene 0 | ") and got[1:] == ["SA1 | Remark: check the vial", "SA2"]


def test_merged_cells_and_comments():
    merged = '<mergeCells><mergeCell ref="A2:A4"/><mergeCell ref="B1:C1"/><mergeCell ref="A5:A1048576"/></mergeCells>'
    more = {"xl/_rels/s0.xml.rels": '<R><Relationship Id="c" Type="x/comments" Target="c.xml"/></R>', "xl/c.xml":
            '<comments><commentList><comment ref="B3"><text><r><t>order </t></r><r><t>more</t></r></text></comment>'
            '<comment ref="Z99"><text><t>alone</t></text></comment></commentList></comments>'}
    got = lines(xlsx(("S", row("House", "Room", number=1) + row("North", "lab", number=2) + row(None, "store", number=3)
                      + row(None, "office", number=4) + row("South", "hall", number=5), "", merged, "visible"), more=more))
    assert got == ["House | Room", "North | lab", "North | store", "North | office", "South | hall",
                   "Comment on B3 (North, Room): order more", "Comment on Z99: alone"]


# --- what a cell shows ----------------------------------------------------------------------

def test_number_formats():
    for value, code, want in (
            (45321, "dd.mm.yyyy", "30.01.2024"), (45321, "yyyy-mm-dd", "2024-01-30"), (45321.5, "d/m/yy h:mm AM/PM", "30/1/24 12:00 PM"),
            (45321, "[$-407]d. mmmm yyyy", "30. Januar 2024"), (45321.4465, "hh:mm:ss", "10:42:58"), (1.5, "[h]:mm", "36:00"),
            (0.19, "0%", "19%"), (0.1234, "0.0%", "12.3%"), (1234.5, '#,##0.00 "€"', "1234.50 €"), (1307, "00000", "01307"),
            (1234.5, "[$€-407] 0.00", "€ 1234.50"), (-5, "0.00;(0.00)", "(5.00)"), (-5, "0.00", "-5.00"), (12345, "0.0E+00", "1.2E+04"),
            (0.1 + 0.2, "General", "0.3"), (6390.0, "General", "6390"), (2.5, "# ?/?", "2.5"), (1.5, "0.##", "1.5"),
            (5, ";;;", None), (0, "0;-0;;@", ""), (5, "@", "5"), (-1, "yyyy", "-1"), (1.5e6, '0.0,,"M"', "1.5M")):
        assert numfmt.show(value, code) == want, (value, code, numfmt.show(value, code))
    assert numfmt.show(0, "yyyy-mm-dd", from_1904=True) == "1904-01-01"


STYLES = ('<numFmts><numFmt numFmtId="170" formatCode="dd.mm.yyyy"/><numFmt numFmtId="171" formatCode=";;;"/></numFmts>'
          '<fonts><font/><font><color rgb="FFFFFFFF"/></font><font><sz val="1"/></font></fonts>'
          '<fills><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF103050"/>'
          '</patternFill></fill></fills><cellXfs><xf/><xf numFmtId="170"/><xf numFmtId="9"/><xf fontId="1"/>'
          '<xf fontId="1" fillId="1"/><xf numFmtId="171"/><xf fontId="2"/></cellXfs>')


def test_values_as_shown_and_formulas():
    formula = '<row r="3"><c r="A3" t="str"><f>A1&amp;"x"</f><v>joined words</v></c><c r="B3"><f>1+1</f><v>2</v></c><c r="C3"><f>1</f></c></row>'
    errors = '<row r="4"><c r="A4" t="inlineStr"><is><t>broken</t></is></c><c r="B4" t="e"><v>#REF!</v></c><c r="C4" t="b"><v>1</v></c></row>'
    got = lines(xlsx(("S", row("name", "until", "share", number=1) + row("Tris", 46081, 0.19, number=2, styles={2: 1, 3: 2}.items())
                      + formula + errors), styles=STYLES))
    assert got == ["name | until | share", "Tris | 28.02.2026 | 19%", "joined words | 2", "broken | #REF! | TRUE"]


def test_hidden_content_is_left_out_and_counted():
    book = xlsx(
        ("Seen", row("name", "SECRET column", number=1) + row("Tris", "SECRET", number=2)
         + row("SECRET row", number=3, props='hidden="1"') + row("SECRET white", number=4, styles={1: 3}.items())
         + row("white on dark", number=5, styles={1: 4}.items()) + row("SECRET format", number=6, styles={1: 5}.items())
         + row("SECRET tiny", number=7, styles={1: 6}.items()), '<cols><col min="2" max="3" hidden="1"/></cols>', "", "visible"),
        ("SECRET", row("SECRET sheet"), "", "", "veryHidden"), styles=STYLES)
    got = sheets.parse(book, NOW)
    assert "SECRET" not in got.text() and "white on dark" in got.text() and "Tris" in got.text()
    assert set(got.meta["hidden"]) == {"invisible", "colour", "tiny"}
    note = DS._about(got.header(), "a.xlsx")
    assert note["hidden_text"] is True and "hidden sheets, rows, columns or cells" in note["note"]
    # A table style or a condition may give the cell a colour, so then white text stays.
    book = xlsx(("S", row("white header", styles={1: 3}.items()), "", '<conditionalFormatting sqref="A1"/>', "visible"), styles=STYLES)
    assert lines(book) == ["white header"]


def test_a_hidden_part_of_a_cell_is_left_out():
    def runs(*parts) -> str:
        return "".join(f"<r>{p}<t>{text}</t></r>" for p, text in parts)
    white, tiny, black = ('<rPr><color rgb="FFFFFFFF"/></rPr>', '<rPr><sz val="1"/></rPr>', '<rPr><color rgb="FF000000"/></rPr>')
    mixed = runs(("", "Visible "), (white, "SECRET "), (tiny, "SECRET "), (black, "words"))
    inline = "<row>" + "".join(f'<c s="{style}" t="inlineStr"><is>{mixed}</is></c>' for style in (0, 4, 3, 5)) + "</row>"
    shared = {"xl/_rels/workbook.xml.rels": '<R><Relationship Id="r0" Type="x/worksheet" Target="s0.xml"/><Relationship Id="st" '
              'Type="x/styles" Target="styles.xml"/><Relationship Id="t" Type="x/sharedStrings" Target="t.xml"/></R>',
              "xl/t.xml": f'<sst xmlns="m"><si>{mixed}</si></sst>'}
    by_index = "<row>" + "".join(f'<c s="{style}" t="s"><v>0</v></c>' for style in (0, 4, 3, 5)) + "</row>"
    for what, content, more in (("inline", inline, None), ("shared", by_index, shared)):
        got = parse(xlsx(("S", content), styles=STYLES, more=more), ".xlsx")
        # On a dark fill white can be read, in a white cell only the black part, and ";;;" shows nothing.
        assert got.text() == "Visible words | Visible SECRET words | words", what
        assert set(got.meta["hidden"]) == {"invisible", "colour", "tiny"}, what
    note = {"xl/_rels/s0.xml.rels": '<R><Relationship Id="c" Type="x/comments" Target="c.xml"/></R>',
            "xl/c.xml": f'<comments><commentList><comment ref="A1"><text>{runs(("", "look"), (tiny, "SECRET"))}</text></comment></commentList></comments>'}
    assert lines(xlsx(("S", row("Tris")), more=note))[-1] == "Comment on A1 (Tris): look"


def test_xls_with_another_code_page():
    at = XLS.index(b"\x42\0\x02\0") + 4
    for page in (1251, 1253, 1254, 850, 932, 10007):
        assert parse(XLS[:at] + page.to_bytes(2, "little") + XLS[at + 2:], ".xls").status == "ok", page


def test_xls():
    got = parse(XLS, ".xls")
    assert got.text().replace("\n\n", "\n").split("\n") == [
        "Device | Number | Checked | Load", "Centrifuge | INV-30001 | 28.02.2026 | 19%", "Scale | INV-2", "Scale | INV-3", "Shaker INV-4"]
    assert set(got.meta["hidden"]) == {"invisible", "colour", "tiny"} and got.blocks[0].sheet == "Stock"


# --- CSV ---------------------------------------------------------------------------------------

def test_csv_encodings_separators_and_quotes():
    text = 'Name;Preis;Größe\r\n"Müller; Söhne";1,5;"zwei\nZeilen"\r\n'
    want = ["Name | Preis | Größe", "Müller; Söhne | 1,5 | zwei Zeilen"]
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "utf-16", "utf-16-le", "utf-16-be"):
        assert lines(text.encode(encoding)) == want, encoding
        assert parse(text.encode(encoding), ".csv").text().split() == " ".join(want).split(), encoding
    for mark in "\t|,":
        assert lines(f"name{mark}n\nTris{mark}5\nEDTA{mark}6\n".encode()) == ["name | n", "Tris | 5", "EDTA | 6"], mark
    assert lines(b"a,b\nx1 yes,2\n" .replace(b",", b";").replace(b"2", b"2,5")) == ["a | b", "x1 yes | 2,5"]
    assert lines(b"sep=|\nname|n\nTris|5\n") == ["name | n", "Tris | 5"]
    assert lines(b"# made by hand\n# time;signal\n1;2\n3;4\n") == ["# made by hand", "time | signal", "[2 rows are only in the file]"]
    assert lines(b"Tris,5\nEDTA,6\n") == ["Tris | 5", "EDTA | 6"], "no header"
    broken = b'name;n\n"never closed;1\n' + b"".join(b"item %d;1\n" % n for n in range(100))
    assert len(lines(broken)) == 102


def test_files_that_are_not_what_they_say():
    book = xlsx(("S", row("words", "more")))
    for data, ext, want in (
            (book, ".csv", "ok"), (book, ".xls", "ok"), (XLS, ".xlsx", "ok"), (b"name\tn\nTris\t5\n", ".xls", "ok"),
            (book[:len(book) // 2], ".xlsx", "damaged"), (b"PK\x03\x04 no zip", ".xlsx", "damaged"), (XLS[:3000], ".xls", "damaged"),
            (d.docx(d.p(d.r("a letter"))), ".xlsx", "damaged"), (b"<html><table>", ".xls", "damaged"), (t.PNG, ".csv", "damaged"),
            (b"\0" * 5000, ".csv", "damaged"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 900
                                             + "EncryptedPackage".encode("utf-16-le"), ".xlsx", "password")):
        assert parse(data, ext).status == want, (data[:10], ext)
    assert parse(b"", ".csv").status == "ok"
    for name in (b"<!DOCTYPE d [<!ENTITY a SYSTEM 'file:///etc/passwd'>]>",
                 b"<!DOCTYPE d [<!ENTITY a 'xx'><!ENTITY b '&a;&a;'>]>"):
        bad = xlsx(("S", ""), more={"xl/x.xml": "<a/>"})
        with zipfile.ZipFile(io.BytesIO(bad)) as z, zipfile.ZipFile(out := io.BytesIO(), "w") as new:
            for n in z.namelist():
                new.writestr(n, name + b'<w xmlns="m"><row><c t="inlineStr"><is><t>a &a; b</t></is></c></row></w>' if n == "xl/s0.xml" else z.read(n))
        assert "root" not in parse(out.getvalue(), ".xlsx").text()


def test_bombs_end_in_a_limit():
    def book(size: int, piece: bytes, start: bytes = b"", target: str = "xl/s0.xml") -> bytes:
        out = io.BytesIO(xlsx(("S", "")))
        with zipfile.ZipFile(out) as z:
            parts = {n: z.read(n) for n in z.namelist() if n != target}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for n, data in parts.items():
                z.writestr(n, data)
            with z.open(target, "w", force_zip64=True) as f:
                f.write(b'<w xmlns="m">' + start)
                for _ in range(size // len(piece)):
                    f.write(piece)
                f.write(b"</w>")
        return out.getvalue()
    for what, data, want in (
            ("a million empty rows", book(6_000_000, b"<row/>" * 1000), ("ok",)),
            ("600 MB in one row", book(600 << 20, b"<c><v>1</v></c>" * 70_000, b"<row>"), ("limit", "damaged")),
            ("1 GB of spaces", book(1 << 30, b" " * (1 << 20)), ("damaged", "limit"))):
        started = time.monotonic()
        got = parse(data, ".xlsx")
        took = time.monotonic() - started
        print(f"       {what}: {len(data)} bytes, {got.status}, {took:.1f} s")
        assert got.status in want and not got.blocks and took < 50 and not d.children(), what
    late = sheets.parse(xlsx(("S", row("words", "more") * 2000)), time.monotonic() - 1)
    assert late.warnings == ["text_cut"], "the time is up"


# --- passages --------------------------------------------------------------------------------

def test_a_passage_has_the_header_and_whole_rows():
    book = xlsx(("Stock", row("Our list") + row("name", "amount", "shelf") + "".join(row(f"compound {n}", n, f"R{n}") for n in range(60))),
                ("Other", row("a remark")))
    doc = sheets.parse(book, NOW)
    text = doc.text()
    passages = doc_chunks.split_rows(doc, "my_stock.xlsx", len, 300)
    assert all(len(p.text) <= 300 for p in passages) and passages[-1].text == "my stock, sheet Other\na remark"
    for p in passages[1:-1]:
        assert p.text.startswith("my stock, sheet Stock\nOur list\nname | amount | shelf\ncompound ") and p.place["sheet"] == "Stock"
        assert p.text.endswith(text[p.place["start"]:p.place["end"]]), "the place is that of the rows"
    found = [line for p in passages for line in p.text.split("\n") if line.startswith("compound")]
    assert found == [f"compound {n} | {n} | R{n}" for n in range(60)]
    long = docparse.Parsed("ok", [docparse.Block("word " * 200 + "x" * 500, "table")])
    cut = doc_chunks.split_rows(long, "a.csv", len, 200)
    assert all(len(p.text) <= 200 for p in cut) and sum(p.text.count("word") for p in cut) == 200
    assert sum(p.text.count("x") for p in cut) == 500 and doc_chunks.split_rows(docparse.Parsed("ok"), "a.csv", len, 200) == []


def test_long_names_and_many_sheets_do_not_fill_the_index():
    table = row("name", "n") + "".join(row(f"compound {n}", n) for n in range(300))
    usual = doc_chunks.split_rows(sheets.parse(xlsx(("S", table)), NOW), "a.xlsx", len, 1000)
    for sheet, name in (("N" * 1_000_000, "a.xlsx"), ("S", "7x" * 120 + ".xlsx"), ("N" * 50_000, "\U0001f9ea " * 60 + ".xlsx")):
        doc = parse(xlsx((sheet, table)), ".xlsx")
        assert len(doc.blocks[0].sheet) <= docparse.MAX_SHEET_NAME
        got = doc_chunks.split_rows(doc, name, len, 1000)
        assert len(got) < 2 * len(usual) and all(len(p.text) <= 1000 for p in got)
    many = sheets.parse(xlsx(*[(f"S{n}", row("ab")) for n in range(2000)]), NOW)
    assert many.warnings == ["text_cut"] and len(many.blocks) <= rows.MAX_FILE / rows.A_SHEET
    # One word that fills a sheet: counting the rest of it each time took 9 seconds.
    counted = []
    word = docparse.Parsed("ok", [docparse.Block("x" * 100_000, "table")])
    cut = doc_chunks.split_rows(word, "a.csv", lambda s: counted.append(len(s)) or len(s), 200)
    assert sum(p.text.count("x") for p in cut) == 100_000 and sum(counted) < 3_000_000


# --- a data file in every other respect -------------------------------------------------------

@contextlib.contextmanager
def as_ann():
    token = current_user_email.set(ANN)
    try:
        yield
    finally:
        current_user_email.reset(token)


BOOK = xlsx(("Stock", row("name", "code") + row("zebra enzyme", "LP-2201")), ("SECRET", row("SECRET"), "", "", "hidden"))


def test_an_upload_is_searchable_and_stays_a_data_file():
    async def body():
        with patch.object(DA, "WRITTEN", (NEW, OLD)):
            up = await DS.upload_document("my stock.xlsx", BOOK, ANN, "c-ann")
            assert (up["status"], up["kind"], up["chunks"], up["size_bytes"], up["hidden_text"]) == ("embedded", "data", 1, len(BOOK), True)
            for index in (NEW, OLD):
                [p] = DA.scroll_points(index=index)
                assert p["chunk_text"] == "my stock, sheet Stock\nname | code\nzebra enzyme | LP-2201", index
            assert next(DA.scroll_points(index=NEW))["sheet"] == "Stock"
            await DS.upload_document("note.txt", b"a zebra", ANN)
            await DS.upload_document("bad.xlsx", b"PK\x03\x04", ANN)
            with as_ann():
                found = await documents.search_user_docs("zebra LP-2201")
                listed = await documents.list_documents()
            assert "run_python" in found["note_spreadsheets"]
            note = listed["note_unsearchable"]
            assert note.startswith("1 spreadsheet(s) cannot") and "bad.xlsx: The file is damaged" in note and "expected" not in note
            by = {x["filename"]: x for x in listed["documents"]}
            assert by["my stock.xlsx"]["status"] == "embedded" and "damaged" in by["bad.xlsx"]["note"]
            path = await DA.file_path(ANN, up["document_id"])
            assert "which code reads too" in await DS.hidden_note(path)
            with as_ann():
                read = await source([{"document_id": up["document_id"]}], mode="extract", question="all rows")
            assert read["outcome"] == "extraction_failed" and "run_python" in read["reason"] and "zebra" not in str(read)
    t.run(body, store=False)


def test_a_long_spreadsheet_does_not_hold_up_the_upload():
    import main
    from fastapi import BackgroundTasks, UploadFile
    long = b"name,code\n" + b"".join(b"zebra enzyme %d,LP-%d\n" % (n, n) for n in range(400))

    async def upload(name, data):
        tasks = BackgroundTasks()
        with patch.object(main, "_require_user_email", lambda r: ANN):
            return await main.api_upload_document(None, tasks, UploadFile(io.BytesIO(data), filename=name), None, None, None), tasks

    async def note() -> str:
        with as_ann():
            return (await documents.list_documents()).get("note_unsearchable", "")

    async def body():
        up, tasks = await upload("short.csv", b"name,n\nTris,5\n")
        assert up["status"] == "embedded" and not tasks.tasks
        up, tasks = await upload("long.csv", long)
        assert (up["status"], up["reason"], up["kind"], up["chunks"]) == ("stored", "busy", "data", 0) and "note" not in up
        assert "long.csv: it is not in the search index yet" in await note()
        await tasks()
        assert len(t.points_of(up["document_id"])) > 5 and not await note()
        # Not even its text is there in time. The parse goes on, and is not done twice.
        real, parses = DS.docparse_run.parse, []

        async def slow(*args):
            parses.append(args)
            await asyncio.sleep(0.3)
            return await real(*args)
        with patch.object(DS.docparse_run, "parse", slow), patch.object(DS, "SHEET_WAIT_S", 0.1):
            up, tasks = await upload("slow.xlsx", BOOK)
            assert (up["status"], up["reason"], up["kind"]) == ("stored", "busy", "data")
            assert "not checked for hidden" in await DS.hidden_note(await DA.file_path(ANN, up["document_id"]))
            await tasks()
        assert len(parses) == 1 and t.points_of(up["document_id"])
        # A text is read as before.
        up, tasks = await upload("long.txt", long)
        assert up["status"] == "embedded" and not tasks.tasks
    t.run(body, store=False)


def test_the_prompt_describes_it_and_does_not_paste_it():
    from chat_service import _resolve_user_content_images

    async def body():
        up = await DS.upload_document("stock.xlsx", BOOK, ANN)
        blocks, attached = await _resolve_user_content_images(
            content=[{"type": "document", "document_id": up["document_id"], "filename": "stock.xlsx"}],
            user_email=ANN, conversation_id="c-ann", ephemeral=True)
        said = blocks[0]["text"]
        assert said.startswith("[Attached data file: stock.xlsx (") and "zebra" not in said and "SECRET" not in said
        assert "It has hidden sheets" in said and attached[0]["kind"] == "data"
    t.run(body, store=False)


def test_the_note_is_only_for_spreadsheets():
    async def body():
        await DS.upload_document("note.txt", b"a zebra", ANN)
        with as_ann():
            found = await documents.search_user_docs("zebra")
        assert found["results"] and "note_spreadsheets" not in found
    t.run(body, store=False)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
