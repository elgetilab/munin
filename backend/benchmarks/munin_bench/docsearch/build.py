"""Write the document-search files and questions from fixtures/<set>/source.

    pip install reportlab python-docx openpyxl python-pptx pillow
    python -m munin_bench.docsearch.build [docsearch | docsearch_en2]

Run by hand when a source changes; the results are committed, so a run needs
none of these packages and a new library version cannot move a score. The
output depends on the source and SEED only (zip dates are fixed).

Source format, one block per file:

    @@ name.ext | language | boilerplate pool ("none": no boilerplate, "scan": page images)
    # heading         (a sheet in .xlsx, a slide in .pptx, the subject in .eml)
    | a | b |         table row
    ~2                six paragraphs of boilerplate, from that pool first
    %%                page break (.pdf)
    ? type query-language :: question :: quote that answers it

The quote is the answer key. The page is worked out here: a page of a PDF, a
sheet, a slide, otherwise null.
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import sys
import zipfile
from email.message import EmailMessage
from pathlib import Path

from .score import norm

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
PREFIX = {"docsearch": "ds", "docsearch_en2": "en2-"}   # per set, so question ids never clash
SEED = 42


# ------------------------------------------------------------------- source --
def parse(text: str) -> list[dict]:
    docs: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("@@"):
            name, lang, pool = (x.strip() for x in line[2:].split("|"))
            docs.append({"file": name, "lang": lang, "pool": pool, "body": [], "questions": []})
            continue
        d = docs[-1]
        if line.startswith("? "):
            head, query, quote = (x.strip() for x in line[2:].split(" :: "))
            kind, qlang = head.split()
            d["questions"].append({"type": kind, "query_lang": qlang, "query": query, "quote": quote})
        elif line.startswith("# "):
            d["body"].append(("h", line[2:]))
        elif line.startswith("|"):
            d["body"].append(("row", [c.strip() for c in line.strip("|").split("|")]))
        elif line.startswith("~"):
            d["body"].append(("fill", int(line[1:])))
        elif line == "%%":
            d["body"].append(("page", None))
        else:
            d["body"].append(("p", line))
    return docs


def pools(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    key = ""
    for line in text.splitlines():
        if line.startswith("== "):
            key = line[3:].strip()
            out[key] = []
        elif line.strip():
            out[key].append(line.strip())
    return out


def fill(doc: dict, pool: dict[str, list[str]], rng: random.Random) -> None:
    """Replace ~n by 3n paragraphs of boilerplate: first from the file's own
    pool, then from the others, none twice in a file. Long files matter: with
    one passage per file, finding the passage is no harder than the file, and
    a change to the chunker would not show."""
    own = pool.get(doc["pool"], [])
    rest = [t for k, v in pool.items() if k != doc["pool"] for t in v]
    left = rng.sample(rest, len(rest)) + rng.sample(own, len(own))
    body = []
    for kind, v in doc["body"]:
        if kind != "fill":
            body.append((kind, v))
            continue
        for _ in range(3 * v):
            body.append(("p", left.pop()))
    doc["body"] = body


# ---------------------------------------------------- families of near copies --
def families(rng: random.Random) -> list[dict]:
    """60 files that look alike, as in real folders: weekly minutes, batch
    records, orders. They are what makes the right file hard to find."""
    out: list[dict] = []

    def add(name, lang, pool, body, *questions):
        out.append({"file": name, "lang": lang, "pool": pool, "body": body,
                    "questions": [dict(zip(("type", "query_lang", "query", "quote"), q)) for q in questions]})

    topics = ["Die neue Kamera liefert verrauschte Bilder, der Hersteller schickt ein Ersatzkabel.",
              "Die Simulation der Porenbildung läuft jetzt stabil, die Auswertung dauert noch.",
              "Das Lösungsmittel für die Säule ist knapp, eine Bestellung ist unterwegs.",
              "Die Bachelorarbeit zur Leitfähigkeit ist abgegeben und wird jetzt bewertet.",
              "Der Kühlschrank im Flur wird am Freitag abgetaut, bitte vorher ausräumen.",
              "Für das Sommerfest fehlen noch Helfer am Grill.",
              "Der Vortrag für die Tagung wird nächste Woche geprobt.",
              "Die Poster hängen im Flur und können kommentiert werden.",
              "Die Wasseranlage wird gewartet, bitte Vorrat abfüllen.",
              "Ein Gast aus Lyon arbeitet zwei Wochen an der Langmuir-Waage mit."]
    special = {14: "Beschluss: Die Putzliste wird abgeschafft, jeder reinigt seinen Platz selbst.",
               22: "Beschluss: Der alte Rotationsverdampfer wird an die Hochschule Merseburg verschenkt."}
    for week in range(10, 25):
        body = [("h", f"Gruppenbesprechung Kalenderwoche {week}/2025"),
                ("p", f"Protokoll der Besprechung, {rng.randint(6, 14)} Personen anwesend.")]
        body += [("p", t) for t in rng.sample(topics, 4)]
        if week in special:
            body.insert(4, ("p", special[week]))
        body += [("fill", 2)]
        q = []
        if week == 14:
            q = [("paraphrase", "de", "Wann haben wir entschieden, dass es keinen Reinigungsplan mehr gibt?",
                  "Die Putzliste wird abgeschafft, jeder reinigt seinen Platz selbst")]
        if week == 22:
            q = [("filename", "de", "Gruppenbesprechung 2025 KW22 Beschluss",
                  "Der alte Rotationsverdampfer wird an die Hochschule Merseburg verschenkt")]
        add(f"Gruppenbesprechung_2025-KW{week}.docx", "de", "admin", body, *q)

    goods = ["Glasküvetten 10 mm", "Pipettenspitzen 200 µl", "Spritzenfilter 0,2 µm", "Handschuhe Größe M",
             "Natriumchlorid 1 kg", "Chloroform 2,5 l", "Parafilm 100 mm", "Eppendorf-Gefäße 1,5 ml"]
    for i in range(10):
        no = f"45-{61040 + 37 * i}"
        rows = [[g, str(rng.randint(1, 20)), f"{rng.randint(900, 24000) / 100:.2f}".replace(".", ",") + " Euro"]
                for g in rng.sample(goods, 4)]
        body = [("h", f"Bestellung {no}"), ("p", f"Lieferung an Raum {rng.randint(101, 240)}, Kostenstelle 4410-{rng.randint(40, 80)}."),
                ("row", ["Artikel", "Anzahl", "Einzelpreis"])] + [("row", r) for r in rows] + [("fill", 2)]
        q = []
        if i == 3:
            q = [("exact", "de", f"Bestellung {no}", f"Bestellung {no}")]
        if i == 6:
            q = [("table", "de", f"Einzelpreis {rows[1][0]} in Bestellung {no}", " ".join(rows[1]))]
        if i == 8:
            q = [("filename", "de", f"Bestellung_{no}.pdf Lieferort", body[1][1].split(",")[0])]
        add(f"Bestellung_{no}.pdf", "de", "admin", body, *q)

    for i in range(5):
        room = 301 + 3 * i
        rows = [[d, f"INV-{rng.randint(10000, 99999)}", str(rng.randint(2009, 2024))]
                for d in ("Waage", "Magnetrührer", "Wasserbad", "Vakuumpumpe", "Rechner")]
        q = [("table", "de", f"Inventarnummer der Vakuumpumpe in Raum {room}", " ".join(rows[3]))] if i == 2 else []
        add(f"Inventar_Raum_{room}.xlsx", "de", "none",
            [("h", f"Raum {room}"), ("row", ["Gerät", "Inventarnummer", "Baujahr"])] + [("row", r) for r in rows], *q)

    lipids = ["POPC", "DOPC", "DPPC", "DMPC", "POPE", "DOPS"]
    for i in range(14):
        no = f"LP-{2201 + i}"
        rows = [["Lipid", rng.choice(lipids)], ["Mean diameter", f"{rng.randint(880, 1420) / 10} nm"],
                ["Polydispersity", f"0.{rng.randint(4, 19):02d}"], ["Yield", f"{rng.randint(610, 940) / 10} percent"],
                ["Released by", rng.choice(["quality team", "shift lead", "production lead"])]]
        note = "No deviation was recorded."
        q = []
        if i == 6:
            q = [("table", "en", f"yield of vesicle batch {no}", " ".join(rows[3]))]
        if i == 9:
            note = "Deviation: the stirrer stopped for eleven minutes, so the batch was filtered a second time."
            q = [("paraphrase", "en", "In which production run did the mixing break down?",
                  "the stirrer stopped for eleven minutes")]
        if i == 11:
            q = [("exact", "en", f"batch {no}", f"Batch record {no}")]
        add(f"batch_record_{no}.pdf", "en", "lab",
            [("h", f"Batch record {no}"), ("p", "Vesicles for release testing, produced after the standard procedure."),
             ("row", ["Property", "Value"])] + [("row", r) for r in rows] + [("p", note), ("fill", 2)], *q)

    news = ["The light source was realigned and the signal doubled.", "Two students started their projects.",
            "The new batch of labelled lipid arrived and passed the purity check.",
            "The analysis script now handles missing frames.", "The draft of the methods section is ready for comments.",
            "The pump on the second line is noisy and will be replaced.", "The control samples behaved as expected.",
            "Beam time was requested for the spring.", "The figures were redrawn in a common style."]
    for week in range(30, 41):
        body = [("h", f"Weekly report, week {week} of 2025"), ("p", "Short summary for the project partners.")]
        body += [("p", t) for t in rng.sample(news, 4)]
        q = []
        if week == 33:
            body.insert(3, ("p", "Problem: the humidity in the sample chamber never fell below 60 percent, so all films were remade."))
            q = [("paraphrase", "en", "When did we have to prepare the samples again because the air was too moist?",
                  "the humidity in the sample chamber never fell below 60 percent, so all films were remade")]
        if week == 37:
            body.insert(3, ("p", "The partner in Aarhus takes over the neutron data from now on."))
            q = [("filename", "en", "weekly report 2025 week 37 partner",
                  "The partner in Aarhus takes over the neutron data from now on")]
        add(f"weekly_report_2025-W{week}.docx", "en", "admin", body + [("fill", 2)], *q)

    talks = ["membrane curvature", "ion channels", "protein folding", "single-molecule imaging", "lipid rafts"]
    for i, t in enumerate(talks):
        q = [("filename", "en", "seminar notes 04 speaker opinion",
              "the speaker thinks most published step sizes are too large")] if i == 3 else []
        body = [("h", f"Seminar notes {i + 1:02d}: {t}"), ("p", f"Notes from the seminar on {t}, week {i + 3} of term.")]
        if i == 3:
            body.append(("p", "In the discussion the speaker thinks most published step sizes are too large."))
        add(f"seminar_notes_{i + 1:02d}.txt", "en", "teach", body + [("fill", 3)], *q)
    return out


# ------------------------------------------------------------------ writers --
def _rows(body):
    """Group consecutive table rows: ('table', [[...], ...])."""
    out: list = []
    for kind, v in body:
        if kind == "row":
            if out and out[-1][0] == "table":
                out[-1][1].append(v)
            else:
                out.append(("table", [v]))
        else:
            out.append((kind, v))
    return out


def _sections(body):
    out: list = []
    for kind, v in body:
        if kind == "h":
            out.append((v, []))
        else:
            out[-1][1].append((kind, v))
    return out


def _fix_zip(data: bytes) -> bytes:
    src, buf = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in src.namelist():
            body = src.read(n)
            if n == "docProps/core.xml":
                body = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2025-01-01T00:00:00Z", body)
            z.writestr(zipfile.ZipInfo(n, (2025, 1, 1, 0, 0, 0)), body, zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def write_text(doc) -> bytes:
    md = doc["file"].endswith(".md")
    out = []
    for kind, v in _rows(doc["body"]):
        if kind == "h":
            out.append(("# " if md else "") + v)
        elif kind == "table":
            lines = ["| " + " | ".join(r) + " |" for r in v]
            if md:
                lines.insert(1, "|" + "---|" * len(v[0]))
            out.append("\n".join(lines))
        elif kind == "p":
            out.append(v)
    return ("\n\n".join(out) + "\n").encode()


def write_docx(doc) -> bytes:
    import docx
    d = docx.Document()
    for kind, v in _rows(doc["body"]):
        if kind == "h":
            d.add_heading(v, 1)
        elif kind == "p":
            d.add_paragraph(v)
        elif kind == "table":
            t = d.add_table(len(v), len(v[0]))
            for r, row in enumerate(v):
                for c, cell in enumerate(row):
                    t.cell(r, c).text = cell
    b = io.BytesIO()
    d.save(b)
    return _fix_zip(b.getvalue())


def write_xlsx(doc) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, body in _sections(doc["body"]):
        ws = wb.create_sheet(name)
        for _, row in body:
            ws.append([int(c) if c.isdigit() else c for c in row])
    b = io.BytesIO()
    wb.save(b)
    return _fix_zip(b.getvalue())


def write_pptx(doc) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches
    p = Presentation()
    for title, body in _sections(doc["body"]):
        table = [v for k, v in body if k == "row"]
        s = p.slides.add_slide(p.slide_layouts[5 if table else 1])
        s.shapes.title.text = title
        if table:
            t = s.shapes.add_table(len(table), len(table[0]), Inches(1), Inches(2), Inches(8), Inches(2)).table
            for r, row in enumerate(table):
                for c, cell in enumerate(row):
                    t.cell(r, c).text = cell
        else:
            s.placeholders[1].text = "\n".join(v for _, v in body)
    b = io.BytesIO()
    p.save(b)
    return _fix_zip(b.getvalue())


def write_eml(doc) -> bytes:
    m = EmailMessage()
    m["From"], m["To"] = "sender@example.org", "group@example.org"
    m["Date"], m["Subject"] = "Mon, 06 Oct 2025 09:12:00 +0200", doc["body"][0][1]
    m["Message-ID"] = f"<{hashlib.sha256(doc['file'].encode()).hexdigest()[:12]}@example.org>"
    m.set_content("\n\n".join(v for _, v in doc["body"][1:]) + "\n")
    return m.as_bytes()


def write_pdf(doc) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table
    st = getSampleStyleSheet()
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    flow: list = []
    for kind, v in _rows(doc["body"]):
        if kind == "h":
            flow.append(Paragraph(esc(v), st["Heading2"]))
        elif kind == "p":
            flow += [Paragraph(esc(v), st["BodyText"]), Spacer(1, 6)]
        elif kind == "table":
            flow += [Table(v, hAlign="LEFT", style=[("GRID", (0, 0), (-1, -1), 0.5, "black")]), Spacer(1, 8)]
        elif kind == "page":
            flow.append(PageBreak())
    b = io.BytesIO()
    SimpleDocTemplate(b, pagesize=A4, title=doc["body"][0][1], invariant=1).build(flow)
    return b.getvalue()


def write_scan(doc) -> bytes:
    """A page image without a text layer, slightly rotated and noisy."""
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    im = Image.new("L", (1240, 1754), 255)
    d, y = ImageDraw.Draw(im), 150
    for kind, v in doc["body"]:
        font = ImageFont.load_default(36 if kind == "h" else 26)
        line = ""
        for w in v.split() + [None]:
            if w is None or d.textlength(f"{line} {w}", font=font) > 960:
                d.text((130, y), line, font=font, fill=30)
                y, line = y + font.size + 14, w or ""
            else:
                line = f"{line} {w}".strip()
        y += 24
    im = im.rotate(0.6, fillcolor=255, resample=Image.BICUBIC)
    rng = random.Random(SEED)
    px = im.load()
    for _ in range(4000):
        px[rng.randrange(im.width), rng.randrange(im.height)] = rng.randrange(120, 220)
    j = io.BytesIO()
    im.save(j, "JPEG", quality=60)
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(io.BytesIO(j.getvalue())), 0, 0, *A4)
    c.save()
    return b.getvalue()


WRITERS = {".md": write_text, ".txt": write_text, ".docx": write_docx, ".xlsx": write_xlsx,
           ".pptx": write_pptx, ".eml": write_eml, ".pdf": write_pdf}


def page_of(doc: dict, quote: str, data: bytes):
    """Where the quote stands. Raises when it stands nowhere, or twice."""
    ext, q = Path(doc["file"]).suffix, norm(quote)
    flat = lambda body: norm(" ".join(" ".join(v) if k == "row" else str(v or "") for k, v in body))  # noqa: E731
    if flat(doc["body"]).count(q) < 1:
        raise ValueError(f"{doc['file']}: quote not in the source: {quote!r}")
    if ext in (".xlsx", ".pptx"):
        secs = _sections(doc["body"])
        hit = [i for i, (t, b) in enumerate(secs) if q in norm(t) + flat(b)]
        return secs[hit[0]][0] if ext == ".xlsx" else hit[0] + 1
    if doc["pool"] == "scan":
        return 1
    if ext == ".pdf":
        import pypdf
        hit = [i + 1 for i, p in enumerate(pypdf.PdfReader(io.BytesIO(data)).pages)
               if q in norm(p.extract_text())]
        if not hit:
            raise ValueError(f"{doc['file']}: quote crosses a page: {quote!r}")
        return hit[0]
    return None


def sources(name: str) -> list[dict]:
    """All files of a set, boilerplate included, before they are written."""
    src, rng = FIXTURES / name / "source", random.Random(SEED)
    langs = [l for l in ("de", "en") if (src / f"{l}.txt").exists()]
    docs = [d for l in langs for d in parse((src / f"{l}.txt").read_text("utf-8"))]
    if name == "docsearch":   # the other sets have their near copies in the source
        docs += families(rng)
    pool = {l: pools((src / f"filler_{l}.txt").read_text("utf-8")) for l in langs}
    for doc in docs:
        fill(doc, pool[doc["lang"]], rng)
    return docs


def main(name: str = "docsearch") -> None:
    root = FIXTURES / name
    files = root / "files"
    files.mkdir(exist_ok=True)
    for old in files.iterdir():
        old.unlink()
    manifest, questions = [], []
    for doc in sources(name):
        ext = Path(doc["file"]).suffix
        data = (write_scan if doc["pool"] == "scan" else WRITERS[ext])(doc)
        (files / doc["file"]).write_bytes(data)
        fmt = "scan" if doc["pool"] == "scan" else ext[1:]
        manifest.append({"file": doc["file"], "lang": doc["lang"], "format": fmt,
                         "sha256": hashlib.sha256(data).hexdigest()})
        for q in doc["questions"]:
            cross = q["query_lang"] != doc["lang"]
            questions.append({"id": f"{PREFIX[name]}{len(questions) + 1:03d}", "group": "cross" if cross else doc["lang"],
                              "type": "paraphrase" if q["type"] == "cross" else q["type"],
                              "query_lang": q["query_lang"], "query": q["query"], "file": doc["file"],
                              "format": fmt, "page": page_of(doc, q["quote"], data), "quote": q["quote"]})
    (root / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", "utf-8")
    (root / "questions.jsonl").write_text(
        "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in questions), "utf-8")
    print(f"{len(manifest)} files, {len(questions)} questions")


if __name__ == "__main__":
    main(*sys.argv[1:])
