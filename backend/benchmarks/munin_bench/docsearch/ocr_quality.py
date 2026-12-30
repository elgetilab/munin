"""How well scans of uploads are read, by language setting: invented letters in German, English
and both, drawn as pictures in several qualities, then read the way the service reads them
(doc_ocr.py, docparse). Counted are the words that come out right and in the right order.

    docker run --rm --network none --cpus 4 --memory 4g -v "$PWD:/repo:ro" \\
      -v /usr/share/fonts/truetype/liberation:/fonts:ro -e PYTHONPATH=/repo/backend/retrieval \\
      --entrypoint python3 munin-retrieval:latest \\
      /repo/backend/benchmarks/munin_bench/docsearch/ocr_quality.py eng deu deu+eng

The pages are drawn with Debian's Python, which has Pillow because of OCRmyPDF.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

DE = [
"Prüfbericht über die jährliche Überprüfung der Kühlräume im Gebäude Süd. Die Messung begann am 14. März 2025 um 7:45 Uhr und dauerte bis zum späten Nachmittag. Geprüft wurden zwölf Räume, davon neun ohne Beanstandung.",
"In Raum 317 lag die mittlere Temperatur bei 4,6 °C und damit 0,6 Grad über dem zulässigen Höchstwert. Ursache war eine brüchige Türdichtung, durch die ständig warme Luft einströmte. Die Dichtung wurde noch am selben Tag ausgetauscht; die Kosten betrugen 218,40 Euro.",
"Für die Gefriertruhe im Flur gilt weiterhin: Sie darf höchstens zweimal täglich geöffnet werden. Wer größere Mengen einlagern möchte, muss dies mindestens drei Werktage vorher schriftlich ankündigen. Verstöße werden dem Geschäftsführer gemeldet.",
"Außerdem fiel auf, dass die Straßenseite des Gebäudes schlecht gedämmt ist. An heißen Tagen steigt der Stromverbrauch dort um bis zu 17,5 Prozent. Eine Außenjalousie würde voraussichtlich 3.900 Euro kosten und sich nach fünf Jahren lohnen.",
"Die nächste Überprüfung ist für Februar 2026 vorgesehen. Bis dahin sind die Fühler in den Räumen 302, 311 und 318 nachzujustieren. Rückfragen beantwortet die Abteilung für Gebäudetechnik unter der Durchwahl 4471. Bitte bewahren Sie dieses Schreiben gemäß der Aktenordnung zehn Jahre lang auf.",
"Zusätzlich empfehlen wir, die Lüftungsschächte jährlich zu säubern. Im Schacht über dem Labor fanden sich Laub, Staub und ein älterer Schlüsselbund. Die Schlüssel gehören vermutlich zu den Schränken im Erdgeschoss und können beim Hausmeister abgeholt werden."]
EN = [
"Inspection report on the yearly check of the cold rooms in the south building. The measurements began on 14 March 2025 at 7:45 in the morning and lasted until the late afternoon. Twelve rooms were checked, and nine of them had no defects.",
"In room 317 the average temperature was 4.6 °C, which is 0.6 degrees above the highest value allowed. The reason was a brittle door seal that let warm air in all the time. The seal was replaced on the same day, and the repair cost 218.40 euros.",
"The rule for the freezer in the corridor stays the same: it may be opened twice a day at most. Anyone who wants to store larger amounts has to announce this in writing at least three working days before. Violations are reported to the managing director.",
"We also noticed that the street side of the building is poorly insulated. On hot days the use of electricity rises there by up to 17.5 percent. Shutters on the outside would cost about 3,900 euros and would pay for themselves after five years.",
"The next inspection is planned for February 2026. Until then the sensors in rooms 302, 311 and 318 have to be adjusted. The department for building services answers questions under extension 4471. Please keep this letter for ten years, as the filing rules require.",
"In addition we recommend cleaning the ventilation shafts every year. In the shaft above the laboratory we found leaves, dust and an old bunch of keys. The keys probably belong to the cupboards on the ground floor and can be collected from the caretaker."]
MIXED = [DE[0], EN[1], DE[2], EN[3], DE[4], EN[5]]
TEXTS = {"de": DE, "en": EN, "mixed": MIXED}
# Dots per inch, degrees, columns, a bad copy (blurred, noisy, much compressed), size of the letters.
QUALITIES = {
    "300 dpi": (300, 0, 1, False, 11), "150 dpi": (150, 0, 1, False, 11), "100 dpi": (100, 0, 1, False, 11),
    "75 dpi": (75, 0, 1, False, 11), "2 degrees to the left": (300, 2, 1, False, 11),
    "2 degrees to the right": (300, -2, 1, False, 11), "3 degrees to the right": (300, -3, 1, False, 11),
    "5 degrees to the left": (300, 5, 1, False, 11), "on its side": (300, 90, 1, False, 11),
    "two columns": (300, 0, 2, False, 9), "two columns, skewed 1.5": (200, 1.5, 2, False, 9),
    "bad copy": (150, 0.7, 1, True, 10)}
FONTS = ("Serif", "Sans")       # a page in each


def draw(paragraphs, font, dpi, turn, columns, bad, size, colour="L"):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    finer = 4 if dpi < 200 else 1       # drawn larger and then made smaller, as a scanner does
    unit = dpi * finer / 72
    image = Image.new("L", (int(595 * unit), int(842 * unit)), 255)
    pen, letters = ImageDraw.Draw(image), ImageFont.truetype(f"/fonts/Liberation{font}-Regular.ttf", round(size * unit))
    width = (595 - 120 - (columns - 1) * 24) / columns
    lines = []
    for paragraph in paragraphs:
        line = ""
        for word in paragraph.split():
            if pen.textlength(f"{line} {word}".strip(), font=letters) > width * unit:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines += [line, ""]
    rows = -(-len(lines) // columns)
    for n, line in enumerate(lines):
        column, row = divmod(n, rows)
        pen.text(((60 + column * (width + 24)) * unit, (70 + row * size * 1.35) * unit), line, font=letters, fill=20)
    if turn:
        image = image.rotate(turn, resample=Image.BICUBIC, fillcolor=255, expand=turn == 90)
    if bad:
        image = image.filter(ImageFilter.GaussianBlur(0.8 * finer))
    if finer > 1:
        image = image.resize((image.width // finer, image.height // finer), Image.LANCZOS)
    if bad:
        image = Image.blend(image, Image.effect_noise(image.size, 60), 0.25)
    return image.convert(colour)


def draw_all(folder: str) -> None:
    from PIL import Image

    def save(name, pages, dpi, quality=85):
        pages[0].save(f"{folder}/{name}.pdf", save_all=True, append_images=pages[1:], resolution=dpi, quality=quality)
    for lang, paragraphs in TEXTS.items():
        for n, (dpi, *how) in enumerate(QUALITIES.values()):
            save(f"{lang}{n}", [draw(paragraphs, f, dpi, *how) for f in FONTS], dpi, 35 if how[2] else 85)
    for name, dpi, colour, grain in COSTS:
        pages = [draw(DE, f, dpi, 0, 1, False, 11, colour) for f in FONTS]
        if grain:       # a real scan is never as clean as a drawn page, and that costs time
            pages = [Image.blend(p, Image.effect_noise(p.size, 60).convert(colour), 0.3) for p in pages]
        save(name, pages, dpi, 40 if grain else 85)


COSTS = [(f"{dpi} dpi {name}{', paper grain' * grain}", dpi, colour, grain)
         for grain in (False, True) for dpi in (300, 600) for name, colour in (("grey", "L"), ("colour", "RGB"))]


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:[.,:][^\W_]+)*", text)


def right(truth: str, got: str) -> float:
    a, b = words(truth), words(got)
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()) / len(a)


class Memory:
    """The largest sum of what the programs of one run hold, without shared pages counted twice."""

    def __enter__(self):
        self.peak, self.on = 0, True
        self.thread = threading.Thread(target=self._watch)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.on = False
        self.thread.join()

    def _watch(self):
        while self.on:
            total = 0
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    if int(pid) != os.getpid():
                        with open(f"/proc/{pid}/smaps_rollup") as f:
                            total += int(re.search(r"Pss:\s+(\d+)", f.read())[1])
                except (OSError, TypeError):
                    pass
            self.peak = max(self.peak, total // 1024)
            time.sleep(0.02)


def main() -> None:
    folder = tempfile.mkdtemp()
    if sys.argv[1:2] == ["--draw"]:
        return draw_all(sys.argv[2])
    subprocess.run(["/usr/bin/python3", os.path.abspath(__file__), "--draw", folder], check=True)
    os.environ["USER_DOCS_OCR_CACHE_DIR"] = os.path.join(folder, "ocr")
    os.environ.setdefault("CHATS_DB_PATH", os.path.join(folder, "chats.db"))
    import doc_ocr
    import document_access
    from docparse import run

    def read(name: str, setting: str) -> list[str]:
        """The text of the two pages."""
        doc_ocr.WANTED = setting
        with open(f"{folder}/{name}.pdf", "rb") as f:
            raw = f.read()
        found = asyncio.run(run.parse(f"{folder}/{name}.pdf", ".pdf"))
        if found.meta["scans"] != "1-2" or doc_ocr.ocr_pdf(raw, "1-2", 600) != "":
            sys.exit(f"{name} was not read as a scan")
        blocks = asyncio.run(run.parse(document_access.ocr_cache_path(raw, doc_ocr.made_with(), 2), ".pdf")).blocks
        return ["\n".join(b.text for b in blocks if b.page == n) for n in (1, 2)]

    settings = sys.argv[1:] or ["deu+eng"]
    out = {"settings": settings, "words": {}, "cost": {}}
    print("| | " + " | ".join(settings) + " |\n|---" + "|---" * len(settings) + "|")
    for lang, paragraphs in TEXTS.items():
        rows = []
        for n, quality in enumerate(QUALITIES):
            row = [sum(right(" ".join(paragraphs), page) for page in read(f"{lang}{n}", s)) / 2 for s in settings]
            rows.append(row)
            print(f"| {lang}, {quality} | " + " | ".join(f"{v:.3f}" for v in row) + " |", flush=True)
        print(f"| **{lang}, all** | " + " | ".join(f"**{sum(c) / len(c):.3f}**" for c in zip(*rows)) + " |")
        out["words"][lang] = dict(zip(QUALITIES, rows))
    print("\n| A4 page, " + settings[-1] + " | seconds per page | MB at the peak |\n|---|---|---|")
    for name, *_ in COSTS:
        started = time.monotonic()
        with Memory() as memory:
            read(name, settings[-1])
        out["cost"][name] = [(time.monotonic() - started) / 2, memory.peak]
        print(f"| {name} | {out['cost'][name][0]:.1f} | {memory.peak} |", flush=True)
    print(json.dumps(out), file=sys.stderr)


if __name__ == "__main__":
    main()
