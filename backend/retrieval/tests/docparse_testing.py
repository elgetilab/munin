"""Shared by the test_docparse*.py files: small PDF and DOCX files written in code."""
from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO = Path(*HERE.parts[:-3])       # in the image, /app/tests, it is no checkout
FILES = REPO / "backend" / "benchmarks" / "fixtures" / "docsearch"

from docparse import Parsed, run  # noqa: E402

W, H = 595, 842
GREY_IMAGE = (b"<</Type/XObject/Subtype/Image/Width 1/Height 1/ColorSpace/DeviceGray/BitsPerComponent 8/Length 1>>"
              b"stream\n\x80\nendstream")


def text(x: float, y: float, words: str, size: float = 11, before: str = "") -> str:
    """One text object. ``before``: colour, mode or matrix operators."""
    words = words.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return f"q {before} BT /F {size} Tf {x} {y} Td ({words}) Tj ET Q\n"


def rect(x: float, y: float, w: float, h: float, colour: str, how: str = "f") -> str:
    return f"q {colour} {x} {y} {w} {h} re {how} Q\n"


def grid(x: float, top: float, widths: list, height: float, rows: int) -> str:
    out = "0.5 w "
    for n in range(rows + 1):
        out += f"{x} {top - n * height} m {x + sum(widths)} {top - n * height} l S "
    for n in range(len(widths) + 1):
        out += f"{x + sum(widths[:n])} {top} m {x + sum(widths[:n])} {top - rows * height} l S "
    return out + "\n"


def cells(x: float, top: float, widths: list, height: float, rows: list, before: str = "") -> str:
    return "".join(text(x + sum(widths[:c]) + 4, top - (r + 1) * height + 5, cell, before=before)
                   for r, row in enumerate(rows) for c, cell in enumerate(row) if cell)


# Of Helvetica, in thousandths of the size.
WIDTHS = {**dict.fromkeys("abdeghnopquL0123456789", 556), **dict.fromkeys("ckvxyzsJ", 500), **dict.fromkeys("ijl", 222),
          **dict.fromkeys("ft. ", 278), "r": 333, "m": 833, "w": 722, "N": 722}


def width(words: str, size: float) -> float:
    return sum(WIDTHS[c] for c in words) * size / 1000


def justified(words: list, lefts: list, wide: float, top: float, end: float, size: float = 9,
              across: bool = False, before: str = "") -> str:
    """Text set from edge to edge, column after column, every word on its own. It takes
    the words it has room for out of ``words``. ``across``: written line by line over all
    columns, as few programs do."""
    lines = []
    for n, left in enumerate(lefts):
        y = top
        while y > end and words:
            line = [words.pop(0)]
            while words and width(" ".join([*line, words[0]]), size) <= wide:
                line.append(words.pop(0))
            gap = (wide - sum(width(w, size) for w in line)) / max(1, len(line) - 1) if words else 0.278 * size
            x, out = left, ""
            for w in line:
                out += text(round(x, 2), y, w, size, before)
                x += width(w, size) + gap
            lines.append((-y if across else 0, n, out))
            y -= 1.2 * size
    return "".join(out for *_, out in (sorted(lines) if across else lines))


def pdf(*pages, page: str = "", form: str = "") -> bytes:
    """``pages``: content streams; /F is Helvetica, /Im a grey image, /Fm the form with
    the content ``form``, /Clear makes everything transparent. ``page``: more page keys."""
    font = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"
    inside = b"/Resources<</Font<</F 3 0 R>>/XObject<</Im 4 0 R%s>>/ExtGState<</Clear<</ca 0/CA 0>>>>>>"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"", font, GREY_IMAGE,
               b"<</Type/XObject/Subtype/Form/BBox[0 0 %d %d]%s/Length %d>>stream\n%s\nendstream" % (
                   W, H, inside % b"", len(form), form.encode("cp1252"))]
    kids = []
    for content in pages:
        raw = content if isinstance(content, bytes) else content.encode("cp1252")
        kids.append(len(objects) + 1)
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]%s/Contents %d 0 R%s>>" % (
            W, H, inside % b"/Fm 5 0 R", len(objects) + 2, page.encode()))
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(raw), raw))
    objects[1] = b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    return assemble(objects)


def scans(*pages, dpi: int = 150) -> bytes:
    """``pages``: content streams, or pairs of the content that becomes a picture as large as the
    page, as a scanner makes it, and the content over it."""
    import pypdfium2 as pdfium
    out = []
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"]
    for page in pages:
        picture, over = page if isinstance(page, tuple) else (None, page)
        image = b""
        if picture is not None:
            drawn = pdfium.PdfDocument(pdf(picture))[0].render(scale=dpi / 72, grayscale=True).to_numpy()
            raw = zlib.compress(drawn.tobytes())
            objects.append(b"<</Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceGray/BitsPerComponent 8"
                           b"/Filter/FlateDecode/Length %d>>stream\n%s\nendstream" % (*drawn.shape[1::-1], len(raw), raw))
            image, over = b"/XObject<</Scan %d 0 R>>" % len(objects), f"q {W} 0 0 {H} 0 0 cm /Scan Do Q\n{over}"
        raw = over.encode("cp1252")
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(raw), raw))
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Resources<</Font<</F 3 0 R>>%s>>/Contents %d 0 R>>" % (
            W, H, image, len(objects)))
        out.append(len(objects))
    objects[1] = b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(b"%d 0 R" % k for k in out), len(out))
    return assemble(objects)


def assemble(objects: list[bytes]) -> bytes:
    out, where = bytearray(b"%PDF-1.7\n"), []
    for n, body in enumerate(objects, 1):
        where.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (n, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % w for w in where)
    return bytes(out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start))


def bomb(size: int, piece: bytes, layers: int = 1) -> bytes:
    """A page whose content unpacks to ``size`` bytes."""
    squeeze = zlib.compressobj(9)
    block = piece * (1 + (1 << 20) // len(piece))
    raw = b"".join(squeeze.compress(block) for _ in range(size // len(block))) + squeeze.flush()
    for _ in range(layers - 1):
        raw = zlib.compress(raw, 9)
    return assemble([
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length %d/Filter[%s]>>stream\n%s\nendstream" % (len(raw), b"/FlateDecode" * layers, raw),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"])


W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def type3(content: str, matrix: str) -> bytes:
    """A page whose font /T draws a box of 30 x 30 for every character, as dvips and
    ps2pdf define fonts; /F is Helvetica."""
    glyph = b"35 0 0 0 30 30 d1 0 0 30 30 re f"
    names = b"begincmap 1 begincodespacerange <00><ff> endcodespacerange 1 beginbfrange <20><7e><0020> endbfrange endcmap"
    return assemble([
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</T 5 0 R/F 7 0 R>>>>/Contents 4 0 R>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(content), content.encode()),
        b"<</Type/Font/Subtype/Type3/FontMatrix[%s]/FontBBox[0 0 0 0]/CharProcs<</a 6 0 R>>/FirstChar 32/LastChar 126"
        b"/Encoding<</Differences[32%s]>>/Widths[%s]/ToUnicode 8 0 R>>" % (matrix.encode(), b"/a" * 95, b"35 " * 95),
        b"<</Length %d>>stream\n%s\nendstream" % (len(glyph), glyph),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(names), names)])


def docx(body: str, styles: str = "", before: str = "", main: str = "word/document.xml",
         target: str = "styles.xml", header: str = "") -> bytes:
    """A DOCX from the XML inside <w:body>, with the styles inside <w:styles>. ``target``:
    what the relationship calls the part with the styles, which is beside ``main``."""
    out = io.BytesIO()
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"

    def rels(**parts: str) -> str:
        return ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
            f'<Relationship Id="r{n}" Type="{office}{kind}" Target="{to}"/>'
            for n, (kind, to) in enumerate(parts.items())) + "</Relationships>")
    folder, _, name = main.rpartition("/")
    folder += "/" if folder else ""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("_rels/.rels", rels(officeDocument=main))
        z.writestr(f"{folder}_rels/{name}.rels", rels(styles=target, **({"header": "header1.xml"} if header else {})))
        z.writestr(main, f"<w:document {W_NS}>{before}<w:body>{body}</w:body></w:document>")
        z.writestr(f"{folder}styles.xml", f"<w:styles {W_NS}>{styles}</w:styles>")
        if header:
            z.writestr(f"{folder}header1.xml", f"<w:hdr {W_NS}>{header}</w:hdr>")
    return out.getvalue()


def r(words: str, props: str = "") -> str:
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{words}</w:t></w:r>'


def p(*runs: str, props: str = "") -> str:
    return f"<w:p><w:pPr>{props}</w:pPr>{''.join(runs)}</w:p>"


def tc(content: str, props: str = "") -> str:
    return f"<w:tc><w:tcPr>{props}</w:tcPr>{content if content.startswith('<') else p(r(content))}</w:tc>"


def tbl(*rows: list, props: str = "") -> str:
    return f"<w:tbl><w:tblPr>{props}</w:tblPr>" + "".join(f"<w:tr>{''.join(row)}</w:tr>" for row in rows) + "</w:tbl>"


def parse(data: bytes, ext: str = ".pdf") -> Parsed:
    with tempfile.NamedTemporaryFile(suffix=ext) as f:
        f.write(data)
        f.flush()
        return asyncio.run(run.parse(f.name, ext))


def children() -> list[int]:
    """The processes this one started and that still exist."""
    me, out = str(os.getpid()), []
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            if Path(f"/proc/{entry}/stat").read_text().rpartition(")")[2].split()[1] == me:
                out.append(int(entry))
        except OSError:
            pass
    return out
